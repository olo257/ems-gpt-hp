"""Weather-vintage and defrost research. No network, writer or actuation.

Forecasts are valid only from the actual receipt time, not the nominal NWP
run. CO electricity is all-mode measured CO energy; defrost is a learned
covariate, never an additional energy charge on an inclusive prediction.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from math import cos, sin, pi, isfinite, exp, log
from statistics import mean

import numpy as np
from .hourly import Quarter, SLOT, DAY, WARSAW, HORIZON_SLOTS, _ridge
from .hybrid import Hybrid
from .telemetry import MODES
from .modulation_research import Study, profile, EMPTY_STEP


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("explicit timezone required")
    return value.astimezone(timezone.utc)


def _slot(value):
    t = _utc(value)
    if t.minute % 15 or t.second or t.microsecond:
        raise ValueError("UTC quarter boundary required")
    return t


def _number(value, lo, hi):
    if isinstance(value, bool) or not isfinite(value) or not lo <= value <= hi:
        raise ValueError("out-of-range value")


@dataclass(frozen=True)
class Weather:
    start: datetime
    temperature_c: float
    humidity_pct: float
    irradiance_w_m2: float
    wind_m_s: float

    def __post_init__(self):
        object.__setattr__(self, "start", _slot(self.start))
        for v, lo, hi in ((self.temperature_c, -50, 60), (self.humidity_pct, 0, 100),
                          (self.irradiance_w_m2, 0, 1500), (self.wind_m_s, 0, 100)):
            _number(v, lo, hi)


@dataclass(frozen=True)
class Vintage:
    provider: str
    run_id: str
    issued_at: datetime
    received_at: datetime
    rows: tuple[Weather, ...]

    def __post_init__(self):
        if not self.provider.strip() or not self.run_id.strip():
            raise ValueError("provider and run id required")
        issue, receipt = _utc(self.issued_at), _utc(self.received_at)
        if issue > receipt:
            raise ValueError("publication after receipt")
        object.__setattr__(self, "issued_at", issue)
        object.__setattr__(self, "received_at", receipt)
        object.__setattr__(self, "rows", tuple(self.rows))
        if not HORIZON_SLOTS <= len(self.rows) <= 7*96:
            raise ValueError("at least 48h, at most seven days")
        if any(b.start-a.start != SLOT for a,b in zip(self.rows,self.rows[1:])):
            raise ValueError("continuous ordered weather UTC grid required")

    def payload(self):
        return json.dumps(asdict(self), default=lambda v: v.isoformat(),
                          sort_keys=True, separators=(",", ":"), allow_nan=False)

    @property
    def digest(self):
        return sha256(self.payload().encode()).hexdigest()

    @classmethod
    def decode(cls, payload):
        raw = json.loads(payload)
        raw["rows"] = tuple(Weather(**r) for r in raw["rows"])
        return cls(**raw)


class WeatherArchive:
    """In-memory synthetic benchmark fixture, never a production archive.

    Live vintages are persisted only in MariaDB by weather_shadow. The
    synthetic fixture requires a known issue timestamp; the live endpoint
    deliberately does not pretend to have one.
    """
    def __init__(self):
        self._by_digest = {}
        self._identities = {}

    def close(self):
        self._by_digest.clear()
        self._identities.clear()

    def __len__(self):
        return len(self._by_digest)

    def append(self, vintage):
        key = (vintage.provider, vintage.run_id, vintage.issued_at, vintage.received_at)
        digest = vintage.digest
        if key in self._identities and self._identities[key] != digest:
            raise ValueError("conflicting synthetic vintage identity")
        self._identities[key] = digest
        self._by_digest.setdefault(digest, vintage)
        return digest

    def select(self, origin, provider, max_age_hours=12):
        origin = _slot(origin)
        if not 0 < max_age_hours <= 48:
            raise ValueError("max age out of range")
        earliest = origin-timedelta(hours=max_age_hours)
        candidates = sorted((v for v in self._by_digest.values()
                             if v.provider == provider and v.received_at <= origin and v.issued_at >= earliest),
                            key=lambda v: (v.issued_at,v.received_at,v.digest), reverse=True)
        for vintage in candidates:
            offset=(origin-vintage.rows[0].start)//SLOT
            if offset >= 0 and offset+HORIZON_SLOTS <= len(vintage.rows):
                return vintage, vintage.rows[offset:offset+HORIZON_SLOTS]
        return None


@dataclass(frozen=True)
class Observation:
    quarter: Quarter
    available_at: datetime
    humidity_pct: float | None = None
    defrost_minutes: int | None = None
    signed_water_proxy_kw: float | None = None
    compressor_hz: float | None = None
    operating_mode: str | None = None

    def __post_init__(self):
        at = _utc(self.available_at)
        if at < self.quarter.start+SLOT:
            raise ValueError("quarter not yet finalized")
        object.__setattr__(self,"available_at",at)
        if self.humidity_pct is not None:
            _number(self.humidity_pct,0,100)
        if self.defrost_minutes is not None:
            if type(self.defrost_minutes) is not int or not 0 <= self.defrost_minutes <= 15:
                raise ValueError("defrost minutes must be known, 0..15")
        if self.signed_water_proxy_kw is not None:
            _number(self.signed_water_proxy_kw,-30,30)
        if self.compressor_hz is not None:
            _number(self.compressor_hz,0,150)
        if self.operating_mode is not None and self.operating_mode not in MODES:
            raise ValueError("unrecognized operating mode")


def _history(observations, cutoff):
    result={}
    for row in observations:
        if row.quarter.start in result:
            raise ValueError("duplicate observation; resolve versions explicitly")
        result[row.quarter.start]=row
    return {t:r for t,r in result.items() if r.available_at <= cutoff}


def _context(history, origin, cutoff=None):
    cutoff=origin if cutoff is None else cutoff
    tail=[history.get(origin-i*SLOT) for i in range(1,97)]
    if any(r is None or r.available_at>cutoff or r.quarter.electric_kw is None
           or r.quarter.outdoor_c is None for r in tail):
        return None
    return (mean(r.quarter.electric_kw for r in tail),
            mean(r.quarter.outdoor_c for r in tail),
            mean(r.quarter.outdoor_c for r in tail[:24]))


def _bin(temp, humidity):
    return (int(np.floor(temp/3)), int(humidity//10))


def _duty(history, cutoff):
    bins={}
    for r in history.values():
        q=r.quarter
        if r.available_at>cutoff or q.outdoor_c is None or r.humidity_pct is None or r.defrost_minutes is None:
            continue
        key=_bin(q.outdoor_c,r.humidity_pct)
        bins.setdefault(key,[]).append(r.defrost_minutes/15)
    return {k:mean(v) for k,v in bins.items() if len(v)>=24}


def _features(context, origin, rows):
    for i,w in enumerate(rows):
        local=w.start.astimezone(WARSAW)
        phase=2*pi*(local.hour*60+local.minute)/1440
        avg6=mean(x.temperature_c for x in rows[max(0,i-23):i+1])
        yield (*context,w.temperature_c,w.humidity_pct,w.irradiance_w_m2,
               w.wind_m_s,avg6,sin(phase),cos(phase),i/HORIZON_SLOTS)


def humidity_features(temp, rh):
    """Magnus water-vapour approximation; zero RH has no finite dew point.

    Derived only from the same archived forecast, not observed future weather.
    Absolute humidity is g/m³; dew point is °C (not frost point).
    """
    es = 6.112 * exp(17.62 * temp / (243.12 + temp))
    vapour = es * rh / 100
    absolute = 216.7 * vapour / (273.15 + temp)
    gamma = log(vapour / 6.112) if vapour > 0 else None
    dew = 243.12 * gamma / (17.62 - gamma) if gamma is not None else None
    return dew, absolute


def _without_humidity(vector):
    # _features: three context columns, temperature, RH, etc.
    return (*vector[:4], *vector[5:])


def _with_absolute_humidity(vector):
    # Use absolute humidity, rather than redundant RH + dew point + AH.
    return (*vector[:4], humidity_features(vector[3], vector[4])[1], *vector[5:])


def _predict(fitted, vector):
    c,s,b,a=fitted
    # Return energy, not mean power. No negative energy.
    return max(0.,float(a+(np.asarray(vector)-c)/s@b))*.25


MIN_ARCHIVED_ISSUE_DAYS = 7

def issue(observations, archive, origin, provider, *, decision_at=None, historic_decisions=None, historic_candidates=None, include_modulation=False, historical_history=None):
    """B weather, C weather + expected defrost duty. All fitting as of origin.

    Historic issue weather is selected by receipt and model run; training labels
    are only quarters already available now. Inputs at historic issue use only
    data known at that issue. Missing duty does not mean zero. No live fallback
    or production API changes; downstream consumer must decide separately.
    """
    origin=_slot(origin)
    decision_at=origin if decision_at is None else _utc(decision_at)
    if not origin<=decision_at<origin+SLOT:
        raise ValueError("decision outside issue quarter")
    live_decisions=historic_decisions is not None
    historic_decisions=historic_decisions or {}
    history=_history(observations,decision_at)
    chosen=archive.select(origin,provider)
    context=_context(history,origin,decision_at)
    study=Study() if include_modulation else None
    modulation_failed=False
    def modulation_call(fn,*args):
        nonlocal modulation_failed
        if study is None or modulation_failed:return None
        try:return fn(*args)
        except Exception:
            # Optional challenger must not prevent A/B/C archival.
            modulation_failed=True
            return None
    def modulation_metadata(reason,steps):
        if study is None:return {}
        if modulation_failed:
            for step in steps:step.update(EMPTY_STEP)
            return Study().metadata("MODULATION_RESEARCH_FAILED",steps)
        return study.metadata(reason,steps)
    result={"research_only":True,"actuation":False,"issued_at_utc":origin.isoformat(),
            "steps":[],"status":"UNAVAILABLE","reason":None,"training_examples_b":0,
            "training_examples_c":0,"training_vintages":[],
            "humidity_study_kind":"MATCHED_RH_ABSOLUTE_V1"}
    def empty(reason):
        steps=[{"start_utc":(origin+i*SLOT).isoformat(),
                 "weather_kwh":None,"weather_no_humidity_kwh":None,"weather_absolute_humidity_kwh":None,
                 "forecast_rh_pct":None,"forecast_dew_point_c":None,"forecast_absolute_humidity_g_m3":None,"weather_matched_kwh":None,"weather_defrost_kwh":None,"expected_defrost_fraction":None,
                 **(EMPTY_STEP if study is not None else {})} for i in range(HORIZON_SLOTS)]
        extra=modulation_metadata(reason,steps)
        return {**result,**extra,"reason":reason,"steps":steps}
    if study is not None:study.current=modulation_call(profile,history,origin,decision_at)
    if chosen is None:
        return empty("MISSING_OR_STALE_WEATHER")
    vintage,forecast=chosen
    result["weather_digest"]=vintage.digest
    result["weather_received_at_utc"]=vintage.received_at.isoformat()
    if context is None:
        return empty("MISSING_CAUSAL_24H_CONTEXT")
    x,y,xc,yc=[],[],[],[]
    if not history or min(history)>origin-14*DAY:
        return empty("INSUFFICIENT_14D_HISTORY")
    origins=[]
    if historic_candidates is not None:
        # Sort by clock distance, origin and actual decision. Group by actual
        # UTC date (not nominal days); near-midnight windows may cross dates.
        # Each model takes the first causally eligible emission, never the one
        # with the best realized forecast error or most target observations.
        def clock_distance(t):
            delta=abs((t.hour-origin.hour)*3600+(t.minute-origin.minute)*60)
            return min(delta,86400-delta)
        by_date={}
        for t,cutoff,snapshot,forecast_id in historic_candidates:
            t,cutoff=_utc(t),_utc(cutoff)
            if origin-40*DAY<=t<origin:
                by_date.setdefault(t.date(),[]).append((t,cutoff,snapshot,forecast_id))
        qualification=[]
        for days in range(0,min(40,(origin-min(history))//DAY)+1):
            day=(origin-days*DAY).date()
            recorded=by_date.get(day,[])
            candidates=sorted((r for r in recorded if clock_distance(r[0])<=10800),
                              key=lambda r:(clock_distance(r[0]),r[0],r[1],r[3]))
            models=("b","c","c_plus") if study is not None else ("b","c")
            initial="NO_RECORDED_ISSUE" if not recorded else "NO_EMISSION_IN_WINDOW" if not candidates else "IMMATURE_48H"
            row={"day_utc":day.isoformat(),"recorded":len(recorded),"in_window":len(candidates),
                 "matured":sum(t+HORIZON_SLOTS*SLOT<=origin for t,_,_,_ in candidates),
                 "rejections":{},**{m:{"examples":0,"reason":initial} for m in models}}
            def reject(model,reason):
                if not row[model]["examples"]:
                    row[model]["reason"]=reason
                    counts=row["rejections"]
                    key=model+":"+reason
                    counts[key]=counts.get(key,0)+1
            def accept(model,count,t,cutoff,snapshot):
                row[model]={"examples":count,"reason":"QUALIFIED","origin_utc":t.isoformat(),
                            "decision_at_utc":cutoff.isoformat(),"snapshot_id":snapshot}
                if source_meta is not None:row[model]["temperature_mapping"]=source_meta
            for earlier,cutoff,snapshot,_ in candidates:
                if earlier+HORIZON_SLOTS*SLOT>origin:continue
                pending=[m for m in models if not row[m]["examples"]]
                if not pending:break
                reason=None
                historic=history;source_meta=None
                if earlier<=cutoff<earlier+SLOT and historical_history is not None:
                    historic,source_meta=historical_history(cutoff)
                if not earlier<=cutoff<earlier+SLOT:
                    reason="INVALID_DECISION_CUTOFF"
                elif historic is None:
                    reason="MISSING_HISTORIC_SOURCE_MAPPING"
                elif (ctx:=_context(historic,earlier,cutoff)) is None:
                    reason="MISSING_CAUSAL_24H_CONTEXT"
                elif (past:=archive.select_recorded(earlier,provider,cutoff,snapshot)) is None:
                    reason="MISSING_PINNED_WEATHER"
                if reason:
                    for m in pending:reject(m,reason)
                    continue
                old_vintage,steps=past
                items=[]
                for lead,(w,f) in enumerate(zip(steps,_features(ctx,earlier,steps))):
                    target=history.get(w.start)
                    if target is not None and target.quarter.electric_kw is not None:
                        items.append((w,lead,f,target.quarter.electric_kw))
                if not items:
                    for m in pending:reject(m,"NO_AVAILABLE_CO_LABELS")
                    continue
                if "b" in pending:
                    x.extend(f for _,_,f,_ in items);y.extend(a for _,_,_,a in items)
                    origins.append(earlier);result["training_vintages"].append(old_vintage.digest)
                    accept("b",len(items),earlier,cutoff,snapshot)
                if "c" not in pending and "c_plus" not in pending:continue
                duty=_duty(historic,cutoff)
                matched=[(w,lead,f,a,risk) for w,lead,f,a in items
                         if (risk:=duty.get(_bin(w.temperature_c,w.humidity_pct))) is not None]
                if "c" in pending:
                    if matched:
                        xc.extend((*f,risk) for _,_,f,_,risk in matched)
                        yc.extend(a for _,_,_,a,_ in matched)
                        accept("c",len(matched),earlier,cutoff,snapshot)
                    else:reject("c","NO_SUPPORTED_DEFROST_BINS")
                if "c_plus" in pending:
                    if not matched:
                        reject("c_plus","NO_SUPPORTED_DEFROST_BINS");continue
                    mod_profile=modulation_call(profile,historic,earlier,cutoff)
                    if modulation_failed:
                        reject("c_plus","MODULATION_RESEARCH_FAILED");continue
                    if not mod_profile.context_ready:
                        reject("c_plus","INSUFFICIENT_RECENT_MODULATION_OR_DEFROST");continue
                    before=len(study.y)
                    for w,lead,f,a,risk in matched:
                        modulation_call(study.add,mod_profile,w,lead,risk,f,a,earlier,old_vintage.digest)
                    count=len(study.y)-before
                    if count:accept("c_plus",count,earlier,cutoff,snapshot)
                    else:reject("c_plus","NO_SUPPORTED_MODULATION_BINS")
            qualification.append(row)
        result["training_qualification"]=qualification
    else:
        for days in range(2,min(40,(origin-min(history))//DAY)+1):
            earlier=origin-days*DAY
            if live_decisions:
                # One actually observed, fully matured issue per day, closest
                # to the matching clock time (bounded deviation). Never replay
                # unrecorded past issue timestamps.
                candidates=[t for t in historic_decisions if abs(t-earlier)<=timedelta(hours=3)
                            and t+HORIZON_SLOTS*SLOT<=origin]
                if not candidates:continue
                earlier=min(candidates,key=lambda t:(abs(t-earlier),t))
                if earlier in origins:continue
            past=archive.select(earlier,provider)
            cutoff=historic_decisions.get(earlier,earlier)
            if not earlier<=cutoff<earlier+SLOT:raise ValueError("invalid historical decision cutoff")
            ctx=_context(history,earlier,cutoff)
            if past is None or ctx is None:
                continue
            duty=_duty(history,cutoff)
            old_vintage,steps=past
            old_digest=old_vintage.digest
            mod_profile=modulation_call(profile,history,earlier,cutoff)
            n_before=len(y)
            for lead,(w,f) in enumerate(zip(steps,_features(ctx,earlier,steps))):
                target=history.get(w.start)
                if target is None or target.quarter.electric_kw is None:
                    continue
                actual=target.quarter.electric_kw
                x.append(f);y.append(actual)
                risk=duty.get(_bin(w.temperature_c,w.humidity_pct))
                if risk is not None:
                    xc.append((*f,risk));yc.append(actual)
                    if study is not None:
                        modulation_call(study.add,mod_profile,w,lead,risk,f,actual,earlier,old_digest)
            if len(y)>n_before:
                origins.append(earlier)
                result["training_vintages"].append(old_digest)
    result["training_examples_b"]=len(y)
    result["training_examples_c"]=len(yc)
    if len(origins)<MIN_ARCHIVED_ISSUE_DAYS:
        return empty("INSUFFICIENT_ARCHIVED_ISSUES")
    fitted=_ridge(x,y)
    fitted_no_humidity=_ridge([_without_humidity(f) for f in x],y)
    fitted_absolute_humidity=_ridge([_with_absolute_humidity(f) for f in x],y)
    fitted_c=_ridge(xc,yc)
    fitted_matched=_ridge([r[:-1] for r in xc],yc)
    if fitted is None:
        return empty("INSUFFICIENT_WEATHER_TRAINING")
    # B and C are independently fitted on inclusive electricity; compare on
    # common holdout slots and publish both coverage and error.
    duty=_duty(history,decision_at)
    result["status"]="RESEARCH_FORECAST"
    modulation_reason=modulation_call(study.prepare,study.current) if study is not None else None
    for lead,(w,f) in enumerate(zip(forecast,_features(context,origin,forecast))):
        risk=duty.get(_bin(w.temperature_c,w.humidity_pct))
        dew,absolute=humidity_features(w.temperature_c,w.humidity_pct)
        result["steps"].append({"start_utc":w.start.isoformat(),
            "weather_kwh":_predict(fitted,f),
            "weather_no_humidity_kwh":_predict(fitted_no_humidity,_without_humidity(f)) if fitted_no_humidity is not None else None,
            "weather_absolute_humidity_kwh":_predict(fitted_absolute_humidity,_with_absolute_humidity(f)) if fitted_absolute_humidity is not None else None,
            "forecast_rh_pct":w.humidity_pct,"forecast_dew_point_c":dew,"forecast_absolute_humidity_g_m3":absolute,
            "weather_matched_kwh":_predict(fitted_matched,f) if fitted_matched is not None and risk is not None else None,
            "weather_defrost_kwh":_predict(fitted_c,(*f,risk)) if fitted_c is not None and risk is not None else None,
            "expected_defrost_fraction":risk,
            **((modulation_call(study.step,w,lead,risk,f,_predict) or EMPTY_STEP) if study is not None else {})})
    if study is not None:result.update(modulation_metadata(modulation_reason,result["steps"]))
    return result


def conditional_cop(hybrid: Hybrid, *, origin, scenario_created_at, ambient_c, supply_c, heat_kw):
    """Separate conditional stable-CO calculation, not unconditional 48h demand.
    Only a separately forecast thermal/supply scenario, already available at
    issuance, may be passed. Actual future heat/supply are prohibited inputs.
    """
    origin=_slot(origin)
    if (_utc(scenario_created_at)>origin or
            _utc(hybrid.validated_through_utc)>origin):
        return None
    estimated=hybrid.predict(ambient_c,supply_c,heat_kw)
    if estimated is None:
        return None
    return {**estimated,"conditional_kwh":estimated["electric_kw"]*.25,
            "conditional_only":True,"defrost_included":False}


def defrost_diagnostic(observations, cutoff):
    history=_history(observations,_utc(cutoff))
    known=[r for r in history.values() if r.defrost_minutes is not None]
    events=[r for r in known if r.defrost_minutes>0]
    proxy=[r.signed_water_proxy_kw for r in events if r.signed_water_proxy_kw is not None]
    return {"known_quarters":len(known),"missing_defrost_quarters":len(history)-len(known),
            "defrost_quarters":len(events),"known_defrost_minutes":sum(r.defrost_minutes for r in events),
            "missing_proxy_quarters":len(events)-len(proxy),
            "known_negative_net_proxy_kwh":sum(max(0,-v)*.25 for v in proxy),
            "defrost_energy_loss_kwh":None,
            "note":"Quarter net water proxy is not gross defrost/recovery loss."}

