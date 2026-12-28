"""Offline-only weather-vintage and defrost research. No network, writer or actuation.

Forecasts are valid only from the actual receipt time, not the nominal NWP
run. CO electricity is all-mode measured CO energy; defrost is a learned
covariate, never an additional energy charge on an inclusive prediction.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from math import cos, sin, pi, isfinite
import sqlite3
from statistics import mean

import numpy as np
from .hourly import Quarter, SLOT, DAY, WARSAW, HORIZON_SLOTS, _ridge
from .hybrid import Hybrid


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
    """Standalone research SQLite file; immutable snapshots, not production SQL."""
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA recursive_triggers=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS weather_vintage(
          digest TEXT PRIMARY KEY, provider TEXT NOT NULL, run_id TEXT NOT NULL,
          issued TEXT NOT NULL, received TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS weather_receipt ON weather_vintage(provider, received);
        CREATE UNIQUE INDEX IF NOT EXISTS weather_identity
          ON weather_vintage(provider, run_id, issued, received);
        CREATE TRIGGER IF NOT EXISTS weather_no_update BEFORE UPDATE ON weather_vintage
        BEGIN SELECT RAISE(ABORT, 'immutable weather vintage'); END;
        CREATE TRIGGER IF NOT EXISTS weather_no_delete BEFORE DELETE ON weather_vintage
        BEGIN SELECT RAISE(ABORT, 'immutable weather vintage'); END;
        """)

    def close(self):
        self.db.close()

    def append(self, vintage):
        # Same exact retrieval is idempotent. A provider re-fetch is retained as a
        # separate vintage (including receipt time); it cannot rewrite history.
        with self.db:
            self.db.execute("""INSERT INTO weather_vintage VALUES (?,?,?,?,?,?)
                ON CONFLICT(digest) DO NOTHING""",
                (vintage.digest, vintage.provider, vintage.run_id,
                 vintage.issued_at.isoformat(), vintage.received_at.isoformat(),
                 vintage.payload()))
        return vintage.digest

    def select(self, origin, provider, max_age_hours=12):
        origin = _slot(origin)
        if not 0 < max_age_hours <= 48:
            raise ValueError("max age out of range")
        earliest = origin-timedelta(hours=max_age_hours)
        for digest,payload in self.db.execute(
            """SELECT digest,payload FROM weather_vintage
               WHERE provider=? AND received<=? AND issued>=?
               ORDER BY issued DESC, received DESC, digest DESC""",
            (provider,origin.isoformat(),earliest.isoformat())):
            vintage=Vintage.decode(payload)
            if vintage.digest != digest:
                raise ValueError("weather vintage integrity error")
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


def _history(observations, cutoff):
    result={}
    for row in observations:
        if row.quarter.start in result:
            raise ValueError("duplicate observation; resolve versions explicitly")
        result[row.quarter.start]=row
    return {t:r for t,r in result.items() if r.available_at <= cutoff}


def _context(history, origin):
    tail=[history.get(origin-i*SLOT) for i in range(1,97)]
    if any(r is None or r.available_at>origin or r.quarter.electric_kw is None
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


def _predict(fitted, vector):
    c,s,b,a=fitted
    # Return energy, not mean power. No negative energy.
    return max(0.,float(a+(np.asarray(vector)-c)/s@b))*.25


def issue(observations, archive, origin, provider):
    """B weather, C weather + expected defrost duty. All fitting as of origin.

    Historic issue weather is selected by receipt and model run; training labels
    are only quarters already available now. Inputs at historic issue use only
    data known at that issue. Missing duty does not mean zero. No live fallback
    or production API changes; downstream consumer must decide separately.
    """
    origin=_slot(origin)
    history=_history(observations,origin)
    chosen=archive.select(origin,provider)
    context=_context(history,origin)
    result={"research_only":True,"actuation":False,"issued_at_utc":origin.isoformat(),
            "steps":[],"status":"UNAVAILABLE","reason":None,"training_examples_b":0,
            "training_examples_c":0,"training_vintages":[]}
    def empty(reason):
        return {**result,"reason":reason,"steps":[{"start_utc":(origin+i*SLOT).isoformat(),
                 "weather_kwh":None,"weather_matched_kwh":None,"weather_defrost_kwh":None,"expected_defrost_fraction":None}
                 for i in range(HORIZON_SLOTS)]}
    if chosen is None:
        return empty("MISSING_OR_STALE_WEATHER")
    if context is None:
        return empty("MISSING_CAUSAL_24H_CONTEXT")
    vintage,forecast=chosen
    result["weather_digest"]=vintage.digest
    result["weather_received_at_utc"]=vintage.received_at.isoformat()
    x,y,xc,yc=[],[],[],[]
    if not history or min(history)>origin-14*DAY:
        return empty("INSUFFICIENT_14D_HISTORY")
    origins=[]
    for days in range(2,min(40,(origin-min(history))//DAY)+1):
        earlier=origin-days*DAY
        past=archive.select(earlier,provider)
        ctx=_context(history,earlier)
        if past is None or ctx is None:
            continue
        duty=_duty(history,earlier)
        old_vintage,steps=past
        n_before=len(y)
        for w,f in zip(steps,_features(ctx,earlier,steps)):
            target=history.get(w.start)
            if target is None or target.quarter.electric_kw is None:
                continue
            actual=target.quarter.electric_kw
            x.append(f);y.append(actual)
            risk=duty.get(_bin(w.temperature_c,w.humidity_pct))
            if risk is not None:
                xc.append((*f,risk));yc.append(actual)
        if len(y)>n_before:
            origins.append(earlier)
            result["training_vintages"].append(old_vintage.digest)
    result["training_examples_b"]=len(y)
    result["training_examples_c"]=len(yc)
    if len(origins)<7:
        return empty("INSUFFICIENT_ARCHIVED_ISSUES")
    fitted=_ridge(x,y)
    fitted_c=_ridge(xc,yc)
    fitted_matched=_ridge([r[:-1] for r in xc],yc)
    if fitted is None:
        return empty("INSUFFICIENT_WEATHER_TRAINING")
    # B and C are independently fitted on inclusive electricity; compare on
    # common holdout slots and publish both coverage and error.
    duty=_duty(history,origin)
    result["status"]="RESEARCH_FORECAST"
    for w,f in zip(forecast,_features(context,origin,forecast)):
        risk=duty.get(_bin(w.temperature_c,w.humidity_pct))
        result["steps"].append({"start_utc":w.start.isoformat(),
            "weather_kwh":_predict(fitted,f),
            "weather_matched_kwh":_predict(fitted_matched,f) if fitted_matched is not None and risk is not None else None,
            "weather_defrost_kwh":_predict(fitted_c,(*f,risk)) if fitted_c is not None and risk is not None else None,
            "expected_defrost_fraction":risk})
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
