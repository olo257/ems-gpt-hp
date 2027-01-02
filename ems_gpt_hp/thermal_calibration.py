"""Offline effective room + hydronic storage model on interval means.

This is not a forecast or a controller. The heat proxy is flow * signed delta-T
in the proven ROOM circuit; floor storage is a lumped energy-delay estimate,
not a measurement of slab temperature or capacity. No PV proxy or filled gaps.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from math import exp, isfinite, sqrt
from hashlib import sha256
from itertools import product
import numpy as np
from .data import SLOT
from .learning_data import as_quarters, aware
from .weather_shadow import dump

CONTRACT = "THERMAL_INTERVAL_RC_V1"
FIREPLACE_CONTRACT = "THERMAL_INTERVAL_RC_FIREPLACE_V1"
TWO_ZONE_CONTRACT = "THERMAL_TWO_ZONE_RC_V1"
REFERENCE_V2_CONTRACT = "THERMAL_TWO_ZONE_REFERENCE_V2"
CONTRACTS = (CONTRACT, FIREPLACE_CONTRACT, TWO_ZONE_CONTRACT, REFERENCE_V2_CONTRACT, "THERMAL_FOUR_ZONE_RC_V1")
DT = .25
TAUS = (.5, 1., 2., 3., 4., 6.)  # unchanged two-zone model grid
HOUSE_TAUS = tuple(i / 2 for i in range(1, 13))
HOUSE_ALGORITHM_REVISION = "HOUSE_DELAY_GRID_0_5H_V4_PHYSICAL_CONSTRAINED"
BURN_IN = 96  # maximum 24 h; four storage time constants per candidate
MIN_TRAIN = 7 * 96
HORIZONS = (6, 12, 24)
MIN_BLOCKS = 2
ROOM_RMSE_LIMIT = .5
ROOM_MAX_LIMIT = 1.5
MIN_IMPROVEMENT = .10


@dataclass(frozen=True)
class FireplaceSettings:
    """Nominal daily profile, never a measurement of combustion or its energy."""
    enabled: bool = False
    start_local: str = "18:00"
    end_local: str = "22:00"
    tail_hours: int = 2
    timezone: str = "Europe/Warsaw"

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.tail_hours) is not int or not 1 <= self.tail_hours <= 4:
            raise ValueError("invalid fireplace enabled/tail option")
        def minute(value):
            if not isinstance(value, str) or len(value) != 5 or value[2] != ":" or not (value[:2]+value[3:]).isascii() or not (value[:2]+value[3:]).isdigit():
                raise ValueError("fireplace time must be HH:MM")
            h,m = map(int,value.split(":"))
            if not 4 <= h <= 23 or m not in (0,15,30,45):
                raise ValueError("fireplace times must be quarter-aligned between 04:00 and 23:45")
            return 60*h+m
        if not 60 <= minute(self.end_local)-minute(self.start_local) <= 720:
            raise ValueError("fireplace requires a same-day 1–12 h window")
        ZoneInfo(self.timezone)

    @classmethod
    def load(cls, raw):
        return cls(raw.get("thermal_fireplace_enabled",False),
                   raw.get("thermal_fireplace_start_local","18:00"),
                   raw.get("thermal_fireplace_end_local","22:00"),
                   raw.get("thermal_fireplace_tail_hours",2),raw["timezone"])

    def metadata(self):
        return {"source":"ASSUMED_LOCAL_DAILY_SCHEDULE","measured":False,
                "start_local":self.start_local,"end_local":self.end_local,
                "timezone":self.timezone,"tail_time_constant_h":self.tail_hours,
                "tail_cutoff_h":3*self.tail_hours}

    def profile(self, start):
        """Mean dimensionless profile in a UTC quarter; tail in elapsed, not wall-clock hours."""
        if not self.enabled:
            return 0.
        start=aware(start).astimezone(timezone.utc)
        end=start+SLOT
        tz=ZoneInfo(self.timezone)
        local_day=start.astimezone(tz).date()
        total=0.
        for day in (local_day-timedelta(days=1),local_day,local_day+timedelta(days=1)):
            a=datetime.combine(day,time.fromisoformat(self.start_local),tz).astimezone(timezone.utc)
            b=datetime.combine(day,time.fromisoformat(self.end_local),tz).astimezone(timezone.utc)
            active=max(0.,(min(end,b)-max(start,a)).total_seconds()/3600)
            lo=max(0.,(start-b).total_seconds()/3600)
            hi=min(3*self.tail_hours,(end-b).total_seconds()/3600)
            tail=self.tail_hours*(exp(-lo/self.tail_hours)-exp(-hi/self.tail_hours)) if hi>lo else 0.
            total+=active+tail
        return total/DT


def _outside_schedule_balance(rows, values, inputs, profiles):
    """Apparent balance on full, stable, dark three-hour blocks outside the assumed profile."""
    blocks=[]
    n=12
    i=0
    while i+n<=len(rows):
        rr=rows[i:i+n]; vv=values[i:i+n]; uu=inputs[i:i+n]; pp=profiles[i:i+n]
        if (all(r.room is not None and r.outdoor is not None for r in rr)
                and all(v is not None and 0<=v<=10 for v in vv)
                and all(u is not None for u in uu) and all(f==0 for f in pp)
                and max(r.room for r in rr)-min(r.room for r in rr)<=.3
                and all(r.room-r.outdoor>=5 for r in rr) and sum(uu)>0):
            blocks.append(1000*sum(uu)/sum(r.room-r.outdoor for r in rr));i+=n
        else:i+=1
    return {"blocks":len(blocks),"window_h":3,"apparent_w_per_k_median":float(np.median(blocks)) if blocks else None,
            "apparent_w_per_k_min":min(blocks) if blocks else None,
            "apparent_w_per_k_max":max(blocks) if blocks else None,
            "interpretation":"OUTSIDE_ASSUMED_PROFILE_NOT_MEASURED_HEAT_LOSS"}


def heat_input(r):
    """Signed room-circuit transfer; never substitute a missing channel with zero.

    Confirmed DHW uses the tank circuit, so CO input is zero, not DHW energy.
    Mixed mode is admitted only with known zero CWU/cooling and signed transfer
    (the existing source guarantees ROOM for that entire quarter).
    """
    if r.mode == "DHW" and r.signed_water_proxy_kw is None:
        return 0.
    if r.mode in {"HEAT", "IDLE", "DEFROST"} or (
            r.mode == "MIXED" and r.dhw == 0 and r.cool == 0):
        return r.signed_water_proxy_kw
    return None


RETRY_MIN_HOURS = 6
RETRY_MIN_QUARTERS = 24

def retry_probe_due(latest, at, last_probe=None):
    """Probe a rejected model at most hourly, from six hours after its run."""
    return bool(latest and not latest.get("accepted") and
        aware(at)-aware(latest["finished_at_utc"])>=timedelta(hours=RETRY_MIN_HOURS) and
        (last_probe is None or aware(at)-aware(last_probe)>=timedelta(hours=1)))

def usable_input_stamps(raw, radiation, end, days, minute_heat=None, climate=None, start=None):
    """Cheap preflight, not a replacement for full training/holdout gates."""
    if climate is not None:
        from .shared_temperature import ESTIMATED_SOURCE
        raw=[dict(r,**{k:None for k in ("room","outdoor") if r.get(k+"_source")==ESTIMATED_SOURCE})
             for r in raw if start is None or aware(r["slot_start_utc"])>=start]
    rows=as_quarters(raw,end,days)
    result=set()
    for r in rows:
        h=heat_input(r)
        if h is None:h=(minute_heat or {}).get(r.start)
        sun=radiation.get(r.start,(None,None))[0]
        if (r.room is not None and r.outdoor is not None and r.wind is not None and
            h is not None and type(sun) in (int,float) and isfinite(sun) and 0<=sun<=1600 and
            (climate is None or (type(climate.get(r.start,{}).get("temperature")) in (int,float) and -30<=climate[r.start]["temperature"]<=55 and type(h) in (int,float) and isfinite(h) and -30<=h<=30))):
            result.add(r.start)
    return result

def retry_data_ready(latest, stamps):
    """Require 24 newly usable quarters or a net improvement to the prior cohort."""
    prior_end=aware(latest["window_end_utc"])
    old=latest.get("usable_input_quarters")
    return (sum(t>=prior_end for t in stamps)>=RETRY_MIN_QUARTERS or
            type(old) is int and len(stamps)-old>=RETRY_MIN_QUARTERS)


def _track(rows, tau, inputs):
    """Mean delivered power on each quarter from exact storage energy balance.

    E=tau*q; E'=input-q. Reset after missing *input*; no room data are consumed.
    Drop four time constants (at most 24 h) after each reset rather than falsely assuming a warm floor.
    """
    q = None
    age = 0
    out = []
    retention = exp(-DT/tau)
    for u in inputs:
        if u is None:
            q = None; age = 0; out.append(None); continue
        if q is None:
            q = u
        delivered = u + (q-u)*(1-retention)*tau/DT
        q = u + (q-u)*retention
        out.append((delivered, tau*q) if age >= min(BURN_IN, int(4*tau/DT)) else None)
        age += 1
    return out


def _forcing(row, radiation, track, fireplace=None):
    if track is None or any(v is None for v in (row.outdoor, row.wind, radiation)):
        return None
    if type(radiation) not in (int, float) or not isfinite(radiation) or not 0 <= radiation <= 1600:
        return None
    # W/m² -> kW/m²; wind remains km/h (HA canonical unit).
    return (row.outdoor, row.wind, radiation/1000., track[0]) + ((fireplace,) if fireplace is not None else ())


def _pair(a, b, fa, fb):
    if a.room is None or b.room is None or fa is None or fb is None:
        return None
    ta, wa, sa, qa = fa[:4]; tb, wb, sb, qb = fb[:4]
    # Midpoint balance between two adjacent *interval means*, not boundary
    # temperature. The two exogenous means approximate this centre-to-centre arc.
    x = ((ta-a.room+tb-b.room)/2, (wa*(ta-a.room)+wb*(tb-b.room))/2,
         (sa+sb)/2, 1., (qa+qb)/2)
    return x + (((fa[4]+fb[4])/2,) if len(fa)==5 else ()), (b.room-a.room)/DT


def _physical_bounds(n):
    # Coefficients in regression: U/C, Uw/C, solar/C, gain/C, 1/C, fire/C.
    bounds={0:(.005,3.),1:(0.,.1),2:(0.,20.),3:(0.,10.)}
    if n==6:bounds[5]=(0.,20.)
    return bounds


def _bounded_fit(z,y,scale):
    """Exact small convex least squares on physical bounds, without SciPy.

    Each ratio constraint is linear in scaled coefficients, e.g.
    0 <= beta_solar <= 20*beta_inverse_capacity. Enumerate active faces,
    minimize LS on each face, and choose the best feasible solution. Solve
    only the small QR-reduced system; no new runtime dependency.
    """
    n=z.shape[1]; cidx=4; limits=_physical_bounds(n)
    q,r=np.linalg.qr(z,mode="reduced"); target=q.T@y
    best=None
    for states in product((0,1,2),repeat=n):
        fixed=np.zeros(n); cols=[]
        # capacity coefficient (scaled inverse capacity) first
        if states[cidx]:
            fixed[cidx]=scale[cidx]*(1/200 if states[cidx]==1 else 1/.5)
        else:
            ccol=np.zeros(n);ccol[cidx]=1.;cols.append(ccol)
        for i,(lo,hi) in limits.items():
            if not states[i]:
                col=np.zeros(n);col[i]=1.;cols.append(col)
            else:
                factor=(lo if states[i]==1 else hi)*scale[i]/scale[cidx]
                if states[cidx]:fixed[i]=factor*fixed[cidx]
                else:cols[0][i]=factor
        if cols:
            basis=np.column_stack(cols)
            solution=np.linalg.lstsq(r@basis,target-r@fixed,rcond=None)[0]
            beta=fixed+basis@solution
        else:beta=fixed
        coeff=beta/scale; inv=coeff[cidx]
        if not 1/200-1e-10<=inv<=1/.5+1e-10:continue
        if any(not lo-1e-9<=coeff[i]/inv<=hi+1e-9 for i,(lo,hi) in limits.items()):continue
        err=float(np.sum((r@beta-target)**2))
        if best is None or err<best[0]:best=err,coeff
    return None if best is None else best[1]


def _fit(pairs, tau, diagnostics=None, details=None):
    def reject(reason):
        if diagnostics is not None:diagnostics[reason]=diagnostics.get(reason,0)+1
        return None
    x, y = np.asarray([p[0] for p in pairs]), np.asarray([p[1] for p in pairs])
    scale = np.linalg.norm(x, axis=0)
    if details is not None:
        details.update(feature_count=int(x.shape[1]), sample_count=len(pairs),
                       no_variation_columns=[int(i) for i in np.flatnonzero(scale<1e-8)])
    if np.any(scale < 1e-8):
        return reject("NO_FEATURE_VARIATION")
    z = x/scale
    coef, _, rank, singular = np.linalg.lstsq(z, y, rcond=None)
    if details is not None:
        condition=float(singular[0]/singular[-1]) if singular[-1]>0 else None
        details.update(rank=int(rank),condition_number=condition if condition is not None and isfinite(condition) else None)
    if rank != x.shape[1] or singular[-1] <= 0 or singular[0]/singular[-1] > 1e4:
        return reject("RANK_OR_CONDITION")
    coef=coef/scale
    names={0:"loss_kw_k",1:"wind_loss_kw_k_per_kmh",2:"solar_gain_kw_per_kwm2",3:"internal_gain_kw",5:"fireplace_gain_kw"}
    limits=_physical_bounds(len(coef))
    def parameters(beta):
        inv=float(beta[4])
        if inv<=0:return None
        return {"room_capacity_kwh_k":1/inv,"floor_delay_h":tau,
                **{names[i]:float(beta[i])/inv for i in limits}}
    bounds={names[i]:v for i,v in limits.items()}
    bounds["room_capacity_kwh_k"]=(.5,200.)
    p=parameters(coef)
    violations={}
    if p is None:violations["room_capacity_kwh_k"]={"direction":"NONPOSITIVE_INVERSE_CAPACITY"}
    else:
        for k,(lo,hi) in bounds.items():
            if not isfinite(p[k]) or not lo<=p[k]<=hi:
                violations[k]={"minimum":lo,"maximum":hi,"direction":"NONFINITE" if not isfinite(p[k]) else "BELOW_MIN" if p[k]<lo else "ABOVE_MAX",
                               "distance_outside":float(lo-p[k] if p[k]<lo else p[k]-hi) if isfinite(p[k]) else None}
    if details is not None:
        details.update(unconstrained_training_rmse_c_per_h=float(np.sqrt(np.mean((x@coef-y)**2))),
                       unconstrained_bound_violations=violations, bound_violations=violations,
                       fit_method="PHYSICAL_CONSTRAINED_LS" if violations else "UNCONSTRAINED_FEASIBLE")
    if violations:
        coef=_bounded_fit(z,y,scale)
        if coef is None:return reject("NO_FEASIBLE_PHYSICAL_FIT")
        p=parameters(coef)
        if p is None:return reject("NONPOSITIVE_CAPACITY")
        # Only roundoff at an already active mathematical boundary is corrected.
        for k,(lo,hi) in bounds.items():
            if not isfinite(p[k]) or not lo-1e-8<=p[k]<=hi+1e-8:return reject("NO_FEASIBLE_PHYSICAL_FIT")
            p[k]=min(hi,max(lo,p[k]))
        inv=1/p["room_capacity_kwh_k"]
        coef=np.array([p[names[i]]*inv if i!=4 else inv for i in range(len(coef))])
    mse=float(np.mean((x@coef-y)**2))
    if details is not None:
        details.update(constrained_training_rmse_c_per_h=sqrt(mse),
                       active_bounds=[k for k,(lo,hi) in bounds.items() if min(abs(p[k]-lo),abs(p[k]-hi))<=1e-8])
    return mse,p,float(singular[0]/singular[-1])


def step(room, fa, fb, p):
    """Implicit midpoint energy balance, no future measured room temperature."""
    ta, wa, sa, qa = fa[:4]; tb, wb, sb, qb = fb[:4]
    ua = p["loss_kw_k"] + p["wind_loss_kw_k_per_kmh"]*wa
    ub = p["loss_kw_k"] + p["wind_loss_kw_k_per_kmh"]*wb
    c = p["room_capacity_kwh_k"]/DT
    forcing = (ua*ta+ub*tb+p["solar_gain_kw_per_kwm2"]*(sa+sb)+qa+qb)/2 + p["internal_gain_kw"]
    if len(fa)==5:forcing+=p["fireplace_gain_kw"]*(fa[4]+fb[4])/2
    return (room*(c-ua/2)+forcing)/(c+ub/2)


def _score(rows, forcing, cut, p, hours):
    n = hours*4
    errors, base, terminal = [], [], []
    blocks = 0
    # Separate non-overlapping holdout arcs per horizon. Burn-in uses past
    # exogenous power only; only the initial measured room initializes an arc.
    i = cut
    while i+n < len(rows):
        if any(rows[j].room is None or forcing[j] is None for j in range(i,i+n+1)):
            i += 1; continue
        room = initial = rows[i].room
        block = []
        for j in range(i,i+n):
            room = step(room, forcing[j], forcing[j+1], p)
            if not isfinite(room) or not -5 <= room <= 55:
                return {"blocks":blocks,"quarters":len(errors),"unstable":True}
            block.append(room-rows[j+1].room)
            base.append(initial-rows[j+1].room)
        errors.extend(block); terminal.append(abs(block[-1])); blocks += 1
        i += n+1
    if not errors:
        return {"blocks":0,"quarters":0}
    rmse = lambda a:sqrt(sum(x*x for x in a)/len(a))
    return {"blocks":blocks,"quarters":len(errors),"rmse_c":rmse(errors),
            "persistence_rmse_c":rmse(base),"max_abs_c":max(map(abs,errors)),
            "terminal_mae_c":sum(terminal)/len(terminal)}


def evaluate(raw, radiation, end, days, minute_heat=None, *, fireplace=None):
    """Chronological 80/20 split; tau chosen by training only, no holdout tuning.

    Radiation maps UTC quarter starts to (mean W/m², provenance digest).
    The hash commits to all consumed quarter data including source identity.
    Only accepted research estimates expose physical parameters.
    """
    rows = as_quarters(raw, end, days)
    raw_by_time={aware(r["slot_start_utc"]):r for r in raw}
    values = [radiation.get(r.start, (None, None))[0] for r in rows]
    minute_heat=minute_heat or {}
    direct=[heat_input(r) for r in rows]
    inputs=[v if v is not None else minute_heat.get(r.start) for r,v in zip(rows,direct)]
    input_sources=["QUARTER" if v is not None else "LIVE_MINUTE_CIRCUIT" if u is not None else None for v,u in zip(direct,inputs)]
    data = [[r.start.isoformat(),r.room,r.outdoor,r.wind,r.mode,u,source,
             raw_by_time.get(r.start,{}).get("source"),raw_by_time.get(r.start,{}).get("room_source"),
             raw_by_time.get(r.start,{}).get("outdoor_source"),raw_by_time.get(r.start,{}).get("room_entity_id"),
             raw_by_time.get(r.start,{}).get("outdoor_entity_id"),
             *radiation.get(r.start,(None,None))] for r,u,source in zip(rows,inputs,input_sources)]
    enabled=fireplace is not None and fireplace.enabled
    profiles=[fireplace.profile(r.start) for r in rows] if enabled else None
    if enabled:data=[FIREPLACE_CONTRACT,fireplace.metadata(),data,profiles]
    out = {"contract":FIREPLACE_CONTRACT if enabled else CONTRACT,"research_only":True,"actuation":False,
           "status":"INSUFFICIENT_HISTORY","accepted":False,
           "input_sha256":sha256(dump([HOUSE_ALGORITHM_REVISION,data]).encode()).hexdigest(),
           "algorithm_revision":HOUSE_ALGORITHM_REVISION,
           "candidate_floor_delays_h":list(HOUSE_TAUS),
           "tested_floor_delays_h":[],"floor_delay_diagnostics":[],
           "window_start_utc":rows[0].start.isoformat() if rows else None,
           "window_end_utc":aware(end).isoformat(),"history_quarters":len(rows),
           "radiation_quarters":sum(v is not None for v in values),
           "heat_input_quarters":sum(u is not None for u in inputs),
           "minute_circuit_quarters":input_sources.count("LIVE_MINUTE_CIRCUIT"),
           "room_quarters":sum(r.room is not None for r in rows),
           "validation_kind":"CONDITIONAL_HINDCAST_INTERVAL_MEANS",
           "thresholds":{"training_pairs":MIN_TRAIN,"blocks_per_horizon":MIN_BLOCKS,
                         "rmse_c":ROOM_RMSE_LIMIT,"max_abs_c":ROOM_MAX_LIMIT,
                         "minimum_improvement_pct":100*MIN_IMPROVEMENT},
           "validation":{},"training_pairs":0,"parameters":None,
           "usable_input_quarters":sum(r.room is not None and r.outdoor is not None and r.wind is not None
                and u is not None and type(v) in (int,float) and isfinite(v) and 0<=v<=1600
                for r,u,v in zip(rows,inputs,values)),
           "fit_diagnostics":{}}
    # Report actual source counts, without claiming that every mapped row is usable.
    from collections import Counter
    out["temperature_provenance"]={"outdoor_quarters_by_entity":dict(Counter(
        raw_by_time[r.start]["outdoor_entity_id"] for r in rows if r.outdoor is not None
        and raw_by_time.get(r.start,{}).get("outdoor_entity_id"))),
        "mapping_status_counts":dict(Counter(raw_by_time[r.start]["thermal_temperature_mapping_status"]
            for r in rows if raw_by_time.get(r.start,{}).get("thermal_temperature_mapping_status")))}
    if enabled:
        out["fireplace"]=fireplace.metadata()
        out["validation_kind"]="CONDITIONAL_HINDCAST_ASSUMED_FIREPLACE_SCHEDULE"
        out["outside_fireplace_schedule_balance"]=_outside_schedule_balance(rows,values,inputs,profiles)
    if not rows:return out
    # Trailing intervals without radiation (provider latency) are not counted as
    # holdout; internal gaps stay explicit. Cut is fixed before model fitting.
    last=max((i for i,v in enumerate(values) if v is not None),default=-1)+1
    if not last:return {**out,"status":"MISSING_RADIATION"}
    rows,values,inputs=rows[:last],values[:last],inputs[:last]
    if enabled:profiles=profiles[:last]
    cut=int(.8*len(rows))
    if cut<len(rows):out["holdout_from_utc"]=rows[cut].start.isoformat()
    if cut < MIN_TRAIN or len(rows)-cut < 2*96+2:
        return out
    # Diagnostic only: a plateau is valid; correlation is not causal solar gain.
    increments=[abs(rows[i+1].room-rows[i].room) for i in range(cut-1)
                if rows[i].room is not None and rows[i+1].room is not None]
    changed=[v for v in increments if v>1e-8]
    lags=(0,2,4,8)
    stamps=[i for i in range(max(lags),cut-1)
            if rows[i].room is not None and rows[i+1].room is not None
            and all(type(values[i-lag]) in (int,float) and isfinite(values[i-lag]) for lag in lags)]
    dy=np.array([(rows[i+1].room-rows[i].room)/DT for i in stamps])
    lag_diagnostics=[]
    for lag in lags:
        v=np.array([values[i-lag] for i in stamps])
        corr=float(np.corrcoef(v,dy)[0,1]) if len(v)>1 and np.std(v)>1e-8 and np.std(dy)>1e-8 else None
        lag_diagnostics.append({"delay_h":lag*DT,"correlation":corr,"pairs":len(stamps)})
    out["measurement_diagnostics"]={"training_room_pairs":len(increments),"unchanged_room_pairs":len(increments)-len(changed),
        "smallest_nonzero_room_change_c":min(changed) if changed else None,
        "median_nonzero_room_change_c":float(np.median(changed)) if changed else None,
        "solar_lag_association":lag_diagnostics,"interpretation":"TRAINING_ONLY_UNADJUSTED_ASSOCIATION_NOT_CAUSAL"}
    # Candidates can have different warm-up lengths. Compare training errors
    # on exactly the same eligible pairs, not on easier/different samples.
    candidates=[]
    diagnostics={}
    for tau in HOUSE_TAUS:
        tracked = _track(rows,tau,inputs)
        forcing = [_forcing(r,v,t,profiles[i] if enabled else None) for i,(r,v,t) in enumerate(zip(rows,values,tracked))]
        pairs = {i:p for i in range(cut-1)
                 if (p:=_pair(rows[i],rows[i+1],forcing[i],forcing[i+1])) is not None}
        out["training_pairs"] = max(out["training_pairs"],len(pairs))
        diagnostic={"floor_delay_h":tau,"warmup_quarters":min(BURN_IN,int(4*tau/DT)),
                    "training_pairs":len(pairs),"common_training_pairs":0,
                    "state":"INSUFFICIENT_VALID_HISTORY","fit_diagnostics":{},"fit_details":{},
                    "missing_training_pairs":max(0,MIN_TRAIN-len(pairs))}
        diagnostics[tau]=diagnostic
        if len(pairs) >= MIN_TRAIN:candidates.append((tau,forcing,pairs))
    out["floor_delay_diagnostics"]=list(diagnostics.values())
    common=set.intersection(*(set(pairs) for _,_,pairs in candidates)) if candidates else set()
    common_order=sorted(common)
    best=None
    for tau,forcing,pairs in candidates:
        diagnostic=diagnostics[tau]
        diagnostic["common_training_pairs"]=len(common)
        if len(common)<MIN_TRAIN:
            out["fit_diagnostics"]["COMMON_PAIRS_INSUFFICIENT"]=1
            diagnostic["state"]="COMMON_PAIRS_INSUFFICIENT"
            continue
        out["tested_floor_delays_h"].append(tau)
        fit=_fit([pairs[i] for i in common_order],tau,diagnostic["fit_diagnostics"],diagnostic["fit_details"])
        for k,v in diagnostic["fit_diagnostics"].items():
            out["fit_diagnostics"][k]=out["fit_diagnostics"].get(k,0)+v
        diagnostic["state"]="FIT_VALID" if fit is not None else "UNIDENTIFIABLE_PARAMETERS"
        if fit is not None and (best is None or fit[0] < best[0]):
            best=(*fit,forcing,len(common))
    if best is None:
        return {**out,"status":"INSUFFICIENT_VALID_HISTORY" if out["training_pairs"]<MIN_TRAIN else "UNIDENTIFIABLE_PARAMETERS"}
    _,p,cond,forcing,n=best
    diagnostics[p["floor_delay_h"]]["state"]="SELECTED_TRAINING_ONLY"
    validation={str(h):_score(rows,forcing,cut,p,h) for h in HORIZONS}
    out.update(validation=validation,training_pairs=n,condition_number=cond)
    if enabled:
        # Fixed selected floor delay, identical training pairs and holdout arcs.
        # This is an ablation, not a separately optimized baseline or a measured fire.
        pairs=next(pairs for tau,_,pairs in candidates if tau==p["floor_delay_h"])
        baseline=_fit([(pairs[i][0][:5],pairs[i][1]) for i in sorted(common)],p["floor_delay_h"])
        if baseline is None:
            out["fireplace_comparison"]={"status":"UNIDENTIFIABLE_BASELINE"}
        else:
            _,bp,_=baseline
            bf=[f[:4] if f is not None else None for f in forcing]
            out["fireplace_comparison"]={"status":"SAME_COHORT_FIXED_FLOOR_DELAY",
                "validation":{str(h):_score(rows,bf,cut,bp,h) for h in HORIZONS}}
    if any(m.get("unstable") for m in validation.values()):return {**out,"status":"UNSTABLE_HOLDOUT"}
    if any(m["blocks"]<MIN_BLOCKS for m in validation.values()):return {**out,"status":"INSUFFICIENT_HOLDOUT"}
    # All horizons must improve persistence, not just one selected winner.
    if any(m["rmse_c"]>ROOM_RMSE_LIMIT or m["max_abs_c"]>ROOM_MAX_LIMIT or
           m["persistence_rmse_c"]<=0 or m["rmse_c"]>(1-MIN_IMPROVEMENT)*m["persistence_rmse_c"]
           for m in validation.values()):return {**out,"status":"HOLDOUT_REJECTED"}
    return {**out,"status":"RESEARCH_ACCEPTED","accepted":True,"parameters":p}

