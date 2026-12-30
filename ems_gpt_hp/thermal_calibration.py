"""Offline effective room + hydronic storage model on interval means.

This is not a forecast or a controller. The heat proxy is flow * signed delta-T
in the proven ROOM circuit; floor storage is a lumped energy-delay estimate,
not a measurement of slab temperature or capacity. No PV proxy or filled gaps.
"""
from __future__ import annotations

from datetime import timedelta
from math import exp, isfinite, sqrt
from hashlib import sha256
import numpy as np
from .data import SLOT
from .learning_data import as_quarters, aware
from .weather_shadow import dump

CONTRACT = "THERMAL_INTERVAL_RC_V1"
DT = .25
TAUS = (.5, 1., 2., 3., 4., 6.)
BURN_IN = 96  # maximum 24 h; four storage time constants per candidate
MIN_TRAIN = 7 * 96
HORIZONS = (6, 12, 24)
MIN_BLOCKS = 2
ROOM_RMSE_LIMIT = .5
ROOM_MAX_LIMIT = 1.5
MIN_IMPROVEMENT = .10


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


def _forcing(row, radiation, track):
    if track is None or any(v is None for v in (row.outdoor, row.wind, radiation)):
        return None
    if type(radiation) not in (int, float) or not isfinite(radiation) or not 0 <= radiation <= 1600:
        return None
    # W/m² -> kW/m²; wind remains km/h (HA canonical unit).
    return (row.outdoor, row.wind, radiation/1000., track[0])


def _pair(a, b, fa, fb):
    if a.room is None or b.room is None or fa is None or fb is None:
        return None
    ta, wa, sa, qa = fa; tb, wb, sb, qb = fb
    # Midpoint balance between two adjacent *interval means*, not boundary
    # temperature. The two exogenous means approximate this centre-to-centre arc.
    x = ((ta-a.room+tb-b.room)/2, (wa*(ta-a.room)+wb*(tb-b.room))/2,
         (sa+sb)/2, 1., (qa+qb)/2)
    return x, (b.room-a.room)/DT


def _fit(pairs, tau):
    x, y = np.asarray([p[0] for p in pairs]), np.asarray([p[1] for p in pairs])
    scale = np.linalg.norm(x, axis=0)
    if np.any(scale < 1e-8):
        return None
    z = x/scale
    coef, _, rank, singular = np.linalg.lstsq(z, y, rcond=None)
    if rank != x.shape[1] or singular[-1] <= 0 or singular[0]/singular[-1] > 1e4:
        return None
    coef = coef/scale
    a, b, solar, gain, inv_c = map(float, coef)
    if inv_c <= 0:
        return None
    c = 1/inv_c
    p = {"loss_kw_k":a*c, "wind_loss_kw_k_per_kmh":b*c,
         "room_capacity_kwh_k":c, "solar_gain_kw_per_kwm2":solar*c,
         "internal_gain_kw":gain*c, "floor_delay_h":tau}
    bounds = {"loss_kw_k":(.005,3.), "wind_loss_kw_k_per_kmh":(0.,.1),
              "room_capacity_kwh_k":(.5,200.), "solar_gain_kw_per_kwm2":(0.,20.),
              "internal_gain_kw":(0.,10.), "floor_delay_h":(.5,6.)}
    if any(not isfinite(p[k]) or not lo <= p[k] <= hi for k,(lo,hi) in bounds.items()):
        return None
    return float(np.mean((x@coef-y)**2)), p, float(singular[0]/singular[-1])


def step(room, fa, fb, p):
    """Implicit midpoint energy balance, no future measured room temperature."""
    ta, wa, sa, qa = fa; tb, wb, sb, qb = fb
    ua = p["loss_kw_k"] + p["wind_loss_kw_k_per_kmh"]*wa
    ub = p["loss_kw_k"] + p["wind_loss_kw_k_per_kmh"]*wb
    c = p["room_capacity_kwh_k"]/DT
    forcing = (ua*ta+ub*tb+p["solar_gain_kw_per_kwm2"]*(sa+sb)+qa+qb)/2 + p["internal_gain_kw"]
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


def evaluate(raw, radiation, end, days, minute_heat=None):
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
             *radiation.get(r.start,(None,None))] for r,u,source in zip(rows,inputs,input_sources)]
    out = {"contract":CONTRACT,"research_only":True,"actuation":False,
           "status":"INSUFFICIENT_HISTORY","accepted":False,
           "input_sha256":sha256(dump(data).encode()).hexdigest(),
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
           "validation":{},"training_pairs":0,"parameters":None}
    if not rows:return out
    # Trailing intervals without radiation (provider latency) are not counted as
    # holdout; internal gaps stay explicit. Cut is fixed before model fitting.
    last=max((i for i,v in enumerate(values) if v is not None),default=-1)+1
    if not last:return {**out,"status":"MISSING_RADIATION"}
    rows,values,inputs=rows[:last],values[:last],inputs[:last]
    cut=int(.8*len(rows))
    if cut<len(rows):out["holdout_from_utc"]=rows[cut].start.isoformat()
    if cut < MIN_TRAIN or len(rows)-cut < 2*96+2:
        return out
    # Candidates can have different warm-up lengths. Compare training errors
    # on exactly the same eligible pairs, not on easier/different samples.
    candidates=[]
    for tau in TAUS:
        tracked = _track(rows,tau,inputs)
        forcing = [_forcing(r,v,t) for r,v,t in zip(rows,values,tracked)]
        pairs = {i:p for i in range(cut-1)
                 if (p:=_pair(rows[i],rows[i+1],forcing[i],forcing[i+1])) is not None}
        out["training_pairs"] = max(out["training_pairs"],len(pairs))
        if len(pairs) >= MIN_TRAIN:candidates.append((tau,forcing,pairs))
    common=set.intersection(*(set(pairs) for _,_,pairs in candidates)) if candidates else set()
    best=None
    out["tested_floor_delays_h"]=[tau for tau,_,_ in candidates]
    for tau,forcing,pairs in candidates:
        if len(common)<MIN_TRAIN:break
        fit=_fit([pairs[i] for i in sorted(common)],tau)
        if fit is not None and (best is None or fit[0] < best[0]):
            best=(*fit,forcing,len(common))
    if best is None:
        return {**out,"status":"INSUFFICIENT_VALID_HISTORY" if out["training_pairs"]<MIN_TRAIN else "UNIDENTIFIABLE_PARAMETERS"}
    _,p,cond,forcing,n=best
    validation={str(h):_score(rows,forcing,cut,p,h) for h in HORIZONS}
    out.update(validation=validation,training_pairs=n,condition_number=cond)
    if any(m.get("unstable") for m in validation.values()):return {**out,"status":"UNSTABLE_HOLDOUT"}
    if any(m["blocks"]<MIN_BLOCKS for m in validation.values()):return {**out,"status":"INSUFFICIENT_HOLDOUT"}
    # All horizons must improve persistence, not just one selected winner.
    if any(m["rmse_c"]>ROOM_RMSE_LIMIT or m["max_abs_c"]>ROOM_MAX_LIMIT or
           m["persistence_rmse_c"]<=0 or m["rmse_c"]>(1-MIN_IMPROVEMENT)*m["persistence_rmse_c"]
           for m in validation.values()):return {**out,"status":"HOLDOUT_REJECTED"}
    return {**out,"status":"RESEARCH_ACCEPTED","accepted":True,"parameters":p}
