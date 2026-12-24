"""Research-only quarter-hour heating electricity and conditional COP backtests.

No sensor/network clients and no controller. All forecast and comparison rows
use the same 15-minute interval as EMS-GPT Core.
Historical measured weather *after* issuance is never an input to demand forecasts.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import cos, sin, pi, sqrt
from statistics import mean
from zoneinfo import ZoneInfo
import csv
import numpy as np
from .data import scalar
from .physics import bounded

SLOT = timedelta(minutes=15)
SLOT_HOURS = 0.25
DAY = timedelta(days=1)
WARSAW = ZoneInfo("Europe/Warsaw")
MIN_TRAIN_DAYS = 14
HORIZON_SLOTS = 192


@dataclass(frozen=True)
class Quarter:
    start: datetime
    electric_kw: float | None
    outdoor_c: float | None
    heat_kw: float | None = None
    inlet_c: float | None = None
    outlet_c: float | None = None
    dhw_kw: float | None = None
    cool_kw: float | None = None

    def __post_init__(self):
        t = self.start
        if isinstance(t, str):
            t = datetime.fromisoformat(t.replace("Z", "+00:00"))
        if t.tzinfo is None or t.utcoffset() is None:
            raise ValueError("explicit timezone required")
        t = t.astimezone(timezone.utc)
        if t.minute % 15 or t.second or t.microsecond:
            raise ValueError("quarter-hour UTC boundary required")
        object.__setattr__(self, "start", t)
        for k, lo, hi in (("electric_kw", 0, 30), ("outdoor_c", -50, 55),
                          ("heat_kw", -20, 30), ("inlet_c", 0, 85),
                          ("outlet_c", 0, 85), ("dhw_kw", 0, 30),
                          ("cool_kw", 0, 30)):
            v = getattr(self, k)
            if v is not None:
                bounded(k, v, lo, hi)


def read_quarters(path):
    with open(path, encoding="utf-8-sig", newline="") as stream:
        r = csv.DictReader(stream)
        if not r.fieldnames or len(set(r.fieldnames)) != len(r.fieldnames):
            raise ValueError("invalid quarter-hour CSV header")
        if not {"start", "electric_kw", "outdoor_c"} <= set(r.fieldnames):
            raise ValueError("required quarter-hour CSV fields missing")
        rows = [Quarter(start=line["start"], **{k: scalar(line.get(k)) for k in Quarter.__dataclass_fields__ if k != "start"}) for line in r]
    index(rows)
    return rows


def index(rows):
    if not rows or any(a.start >= b.start for a, b in zip(rows, rows[1:])):
        raise ValueError("nonempty strictly sorted unique quarter-hour data required")
    times = (rows[-1].start - rows[0].start) // SLOT
    if times > 24 * 366 * 4:
        raise ValueError("research input limited to one year")
    return {r.start: r for r in rows}


def _values(data, origin, n, field):
    vals = [getattr(data[t], field) if t in data else None
            for t in (origin-i*SLOT for i in range(1, n+1))]
    return vals if all(v is not None for v in vals) else None


def _context(data, origin):
    prior = _values(data, origin, 96, "electric_kw")
    outdoor = _values(data, origin, 96, "outdoor_c")
    if prior is None or outdoor is None:
        return None
    return mean(prior), mean(outdoor), mean(outdoor[:24])


def _features(data, context, origin, target):
    """Same feature function for training and issuance; no future data access."""
    if context is None:
        return None
    prev_load, out24, out6 = context
    # Compare the same local quarter on earlier days. For h=24..47 no target-day
    # measurements are used. Select only dates before issuance.
    local = target.astimezone(WARSAW)
    recent = []
    for d in range(1, 8):
        t = (local - d*DAY).astimezone(timezone.utc)
        if t >= origin or t not in data:
            continue
        v = data[t].electric_kw
        if v is not None:
            recent.append(v)
    if len(recent) < 3:
        return None
    phase = 2*pi*(local.hour*60+local.minute)/1440
    return (prev_load, out24, out6, mean(recent), sin(phase), cos(phase),
            (target-origin)/SLOT/HORIZON_SLOTS)


def _ridge(x, y, penalty=10.0):
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if len(x) < 144 or x.ndim != 2 or not np.isfinite(x).all() or not np.isfinite(y).all():
        return None
    center = x.mean(axis=0)
    scales = x.std(axis=0)
    scales = np.where(scales > 1e-8, scales, 1)
    z = (x-center)/scales
    beta = np.linalg.solve(z.T@z+penalty*np.eye(z.shape[1]), z.T@(y-y.mean()))
    return center, scales, beta, float(y.mean())


def _fit_at(data, origin):
    x, y = [], []
    # Only training issues for which the full 48h target horizon is observed
    # by the current issuance. This also avoids mixing label-age distributions.
    start = min(data)
    # Enumerate issuance days from most recent complete 48h horizon backwards.
    for i in range(2, (origin-start)//DAY + 1):
        train_origin = origin-i*DAY
        if train_origin < start + 7*DAY:
            continue
        context = _context(data, train_origin)
        for j in range(HORIZON_SLOTS):
            t = train_origin+j*SLOT
            assert t < origin
            f = _features(data, context, train_origin, t)
            if f is not None and t in data and data[t].electric_kw is not None:
                x.append(f)
                y.append(data[t].electric_kw)
    return _ridge(x, y), len(y)


def _core_proxy(data, origin, target):
    """Core-compatible 7/14/28-day mean over active quarter-hour slots.

    A row is active exactly when its 15-minute energy exceeds 0.02 kWh;
    electric_kw is the row-average power, so the equivalent cut is >0.08 kW.
    The active test runs before aggregation, and the result is slot energy.
    """
    day = target.astimezone(WARSAW).date()
    pairs = []
    for days, weight in ((7, .5), (14, .25), (28, .25)):
        vals = [r.electric_kw for r in data.values()
                if r.start < origin and r.electric_kw is not None
                and r.electric_kw * SLOT_HOURS > 0.02
                and 1 <= (day-r.start.astimezone(WARSAW).date()).days <= days]
        if vals:
            pairs.append((mean(vals) * SLOT_HOURS, weight))
    return sum(v*w for v,w in pairs)/sum(w for _,w in pairs) if pairs else None

def issue(rows, origin):
    data = index(rows)
    if isinstance(origin, str):
        origin = datetime.fromisoformat(origin.replace("Z", "+00:00"))
    if origin.tzinfo is None or origin.utcoffset() is None:
        raise ValueError("issuance timezone required")
    origin = origin.astimezone(timezone.utc)
    if origin.minute % 15 or origin.second or origin.microsecond:
        raise ValueError("issuance quarter-hour boundary required")
    prior = {t:r for t,r in data.items() if t < origin}
    if not prior:
        raise ValueError("no prior history")
    fitted, n = _fit_at(prior, origin)
    context = _context(prior, origin)
    out = []
    for i in range(HORIZON_SLOTS):
        t = origin+i*SLOT
        f = _features(prior, context, origin, t)
        prediction = None
        if f is not None and fitted is not None:
            center, scale, beta, intercept = fitted
            # Nonnegative predicted slot energy; no upper extrapolation claim.
            prediction = max(0.0, float(intercept+(np.asarray(f)-center)/scale@beta) * SLOT_HOURS)
        out.append({"start_utc":t.isoformat(), "candidate_kwh":prediction,
                    "core_proxy_kwh":_core_proxy(prior, origin, t),
                    "persistence_24h_mean_kwh":context[0] * SLOT_HOURS if context is not None else None,
                    "historic_same_slot_kwh":f[3] * SLOT_HOURS if f is not None else None})
    return {"schema_version":1,"research_only":True,"actuation":False,
            "resolution_minutes":15,"horizon_hours":48,"issued_at_utc":origin.isoformat(),
            "training_examples":n,"weather_source":"PAST_24H_AND_6H_ONLY",
            "steps":out}


def _metrics(pairs):
    if not pairs:
        return None
    errors = [p-y for p,y in pairs]
    truth = sum(y for _,y in pairs)
    return {"n":len(pairs), "mae_kwh":mean(map(abs,errors)),
            "rmse_kwh":sqrt(mean(e*e for e in errors)),
            "bias_kwh":mean(errors), "actual_kwh":truth,
            "predicted_kwh":sum(p for p,_ in pairs),
            "wape_pct":100*sum(map(abs,errors))/truth if truth > 0 else None}


def _cop_research(rows):
    """Conditional power estimator evaluated on measured future heat/water.
    NOT a day-ahead forecast or a verified defrost-free COP map.
    """
    def point(r):
        if None in (r.outdoor_c,r.heat_kw,r.electric_kw,r.inlet_c,r.outlet_c,r.dhw_kw,r.cool_kw):
            return None
        if r.heat_kw < .3 or r.electric_kw < .05 or r.dhw_kw > .01 or r.cool_kw > .01:
            return None
        cop = r.heat_kw/r.electric_kw
        if not 1 <= cop <= 8 or r.outlet_c < r.inlet_c:
            return None
        return (r.outdoor_c,(r.inlet_c+r.outlet_c)/2,r.heat_kw),cop,r.electric_kw
    cut = int(len(rows)*.8)
    train = [p for r in rows[:cut] if (p:=point(r)) is not None]
    test = [p for r in rows[cut:] if (p:=point(r)) is not None]
    report = {"research_only":True,"conditional_measured_inputs":True,
              "defrost_not_verified":True,"train_slots":len(train),"eligible_holdout_slots":len(test),
              "train_until_utc":rows[cut-1].start.isoformat() if cut else None,
              "status":"UNAVAILABLE"}
    if len(train)<384 or len(test)<96:
        return report
    x = np.asarray([v for v,_,_ in train])
    y = np.log([c for _,c,_ in train])
    z = np.column_stack([np.ones(len(x)),x])
    coef, _, rank, _ = np.linalg.lstsq(z,y,rcond=None)
    if rank != 4:
        return report
    low, high = x.min(axis=0),x.max(axis=0)
    pairs=[]
    for v,_,actual in test:
        if np.any(np.asarray(v)<low) or np.any(np.asarray(v)>high):
            continue
        estimate = float(coef[0]+np.asarray(v)@coef[1:])
        if not 0 <= estimate <= np.log(8):
            continue
        pairs.append((v[2]/float(np.exp(estimate)),actual))
    metrics = _metrics(pairs)
    coverage = len(pairs)/len(test)
    return {**report,"status":"EXPLORATORY_ONLY","coverage":coverage,"metrics":metrics,
            "coefficients":coef.tolist(),"domain_min":low.tolist(),"domain_max":high.tolist()}


def backtest(rows):
    data = index(rows)
    # Mutually disjoint elapsed 48h windows, first issued at local midnight. No incomplete
    # tail or actual/forecast substitution. Report missing common quarter-hour slots.
    first, last = min(data),max(data)
    origin = (first+MIN_TRAIN_DAYS*DAY).astimezone(WARSAW)
    if origin.hour or origin.minute:
        origin = (origin+DAY).replace(hour=0,minute=0,second=0,microsecond=0)
    origin = origin.astimezone(timezone.utc)
    folds=[]
    paired = {f"{name}_{h}h":[] for name in ("candidate","core_proxy","persistence","same_hour") for h in (24,48)}
    while origin+191*SLOT <= last:
        result = issue(rows,origin)
        common=[]
        for i,s in enumerate(result["steps"]):
            t=origin+i*SLOT
            y=data[t].electric_kw*SLOT_HOURS if t in data and data[t].electric_kw is not None else None
            a,b=s["candidate_kwh"],s["core_proxy_kwh"]
            p,q=s["persistence_24h_mean_kwh"],s["historic_same_slot_kwh"]
            if None in (a,b,p,q,y):
                continue
            common.append((i,a,b,y))
            for name,estimate in (("candidate",a),("core_proxy",b),("persistence",p),("same_hour",q)):
                paired[f"{name}_48h"].append((estimate,y))
                if i<96:
                    paired[f"{name}_24h"].append((estimate,y))
        folds.append({"issued_at_utc":origin.isoformat(),"training_examples":result["training_examples"],
                      "common_slots":len(common),"candidate":_metrics([(a,y) for _,a,b,y in common]),
                      "core_proxy":_metrics([(b,y) for _,a,b,y in common])})
        origin += timedelta(hours=48)
    return {"schema_version":1,"research_only":True,"actuation":False,"resolution_minutes":15,
            "data_origin":"USER_QUARTER_HOUR_CSV_UNVERIFIED","forecast_scope":"CO_ELECTRIC_ONLY",
            "source_slots":len(rows),"start_utc":first.isoformat(),"end_exclusive_utc":(last+SLOT).isoformat(),
            "folds":folds,"requested_slots":HORIZON_SLOTS*len(folds),"metrics":{k:_metrics(v) for k,v in paired.items()},
            "cop":_cop_research(rows),"physical_calibration":"NOT_EVALUATED_QUARTER_HOUR_DATA",
            "core_comparison":"QUARTER_HOUR_PROXY_NOT_ACTUAL_PUBLISHED_CORE_FORECAST"}

