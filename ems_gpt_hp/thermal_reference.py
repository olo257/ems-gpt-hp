"""Frozen two-zone reference V2: separate conditional hindcast, never a fit/controller."""
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from types import MappingProxyType
from .garage_thermal import _valid, _score, step_two
import numpy as np
from .learning_data import as_quarters, aware
from .shared_temperature import ESTIMATED_SOURCE
from .thermal_calibration import (REFERENCE_V2_CONTRACT, MIN_TRAIN, HORIZONS, MIN_BLOCKS,
    ROOM_RMSE_LIMIT, ROOM_MAX_LIMIT, MIN_IMPROVEMENT, _track, _forcing, heat_input)
from .weather_shadow import dump

# Frozen before this independent cohort. No historical fitting inputs are embedded.
REFERENCE_FROM = datetime(2027, 1, 1, 15, tzinfo=timezone.utc)
PARAMETERS = MappingProxyType({
    "home_loss_kw_k": .15, "garage_loss_kw_k": .045, "exchange_kw_k": .05,
    "home_capacity_kwh_k": 5.8, "garage_capacity_kwh_k": 3.5, "floor_delay_h": 3.,
    "home_wind_kw_k_per_kmh": .0015, "garage_wind_kw_k_per_kmh": .0005,
    "home_solar_kw_per_kwm2": 3., "garage_solar_kw_per_kwm2": .5,
    "home_internal_gain_kw": .3, "garage_internal_gain_kw": .1,
    "garage_heat_fraction": .10, "fireplace_gain_kw": 3.,
})


def reference_metadata():
    return {"contract": REFERENCE_V2_CONTRACT, "reference_only": True, "research_only": True,
            "actuation": False, "accepted": False, "reference_from_utc": REFERENCE_FROM.isoformat(),
            "reference_parameters": dict(PARAMETERS), "thresholds": {
                "evaluation_pairs": MIN_TRAIN, "blocks_per_horizon": MIN_BLOCKS,
                "rmse_c": ROOM_RMSE_LIMIT, "max_abs_c": ROOM_MAX_LIMIT,
                "minimum_improvement_pct": 100 * MIN_IMPROVEMENT}}


def _reference_inputs(raw, climate, radiation, end, days, cutover, minute_heat, fireplace):
    end = aware(end)
    start = max(REFERENCE_FROM, aware(cutover), end-timedelta(days=days))
    raw = [dict(r) for r in raw if start <= aware(r['slot_start_utc']) < end]
    for r in raw:
        for channel in ('room', 'outdoor'):
            if r.get(channel+'_source') == ESTIMATED_SOURCE:
                r[channel] = None
    if start < end and not any(aware(r['slot_start_utc']) == start for r in raw):
        raw.insert(0, {'slot_start_utc': start})
    rows = as_quarters(raw, end, days)
    garage = [climate.get(r.start, {}).get('temperature') for r in rows]
    garage = [g if _valid(g, -30, 55) else None for g in garage]
    inputs = []
    for r in rows:
        h = heat_input(r)
        if h is None:
            h = (minute_heat or {}).get(r.start)
        inputs.append(h if _valid(h, -30, 30) else None)
    enabled = fireplace is not None and fireplace.enabled
    profile = [fireplace.profile(r.start) if enabled else None for r in rows]
    sun = [radiation.get(r.start, (None, None))[0] for r in rows]
    track = _track(rows, PARAMETERS['floor_delay_h'], inputs)
    forcing = [_forcing(r,v,q,f) for r,v,q,f in zip(rows,sun,track,profile)]
    valid = [r.room is not None and g is not None and f is not None for r,g,f in zip(rows,garage,forcing)]
    return start, rows, garage, inputs, profile, forcing, valid, fireplace.metadata() if enabled else None


def evaluate_reference(raw, climate, radiation, end, days, cutover, minute_heat=None, *, fireplace=None):
    """Only new measured two-zone data; unchanged immutable assessment."""
    end = aware(end)
    start, rows, garage, inputs, profile, forcing, valid, fp = _reference_inputs(
        raw,climate,radiation,end,days,cutover,minute_heat,fireplace)
    pairs = sum(a and b for a,b in zip(valid,valid[1:]))
    payload = [REFERENCE_V2_CONTRACT, dict(PARAMETERS), start.isoformat(), fp,
        [[r.start.isoformat(), r.room, r.outdoor, r.wind, r.mode, h, g, f,
          radiation.get(r.start)] for r,g,h,f in zip(rows,garage,inputs,profile)]]
    report = {**reference_metadata(), 'status': 'INSUFFICIENT_REFERENCE_HISTORY',
        'thresholds_met': False, 'parameters': None, 'training_pairs': 0,
        'evaluation_pairs': pairs, 'usable_input_quarters': sum(valid), 'history_quarters': len(rows),
        'window_start_utc': min(start,end).isoformat(), 'window_end_utc': end.isoformat(),
        'input_sha256': sha256(dump(payload).encode()).hexdigest(), 'fireplace': fp,
        'validation_kind': 'FROZEN_REFERENCE_CONDITIONAL_HINDCAST', 'validation': {}}
    if not rows:
        return report
    val = {str(h): _score(rows,garage,forcing,0,PARAMETERS,h) for h in HORIZONS}
    report['validation'] = val
    if any(v.get('unstable') for v in val.values()):
        report['status'] = 'REFERENCE_UNSTABLE'
    elif pairs < MIN_TRAIN or any(v['blocks'] < MIN_BLOCKS for v in val.values()):
        pass
    else:
        passed = True
        for v in val.values():
            for zone in ('home','garage'):
                m = v[zone]
                passed &= (m['rmse_c'] <= ROOM_RMSE_LIMIT and m['max_abs_c'] <= ROOM_MAX_LIMIT
                           and m['persistence_rmse_c'] > 0 and
                           m['rmse_c'] <= (1-MIN_IMPROVEMENT)*m['persistence_rmse_c'])
        report.update(status='REFERENCE_THRESHOLDS_MET' if passed else 'REFERENCE_THRESHOLDS_NOT_MET',
                      thresholds_met=bool(passed))
    return report


PREVIEW_HOURS = 24
PREVIEW_LOOKBACK = timedelta(hours=36,minutes=15)  # 4τ burn-in + latest 24h


def reference_losses(home, garage, outdoor, wind):
    """Signed kW (outwards and home → garage); missing inputs stay unknown.

    This is an estimate from the frozen coefficients, not a heat meter.
    """
    p=PARAMETERS
    def loss(zone, temp):
        if not (_valid(temp,-30,55) and _valid(outdoor,-50,55) and _valid(wind,0,150)):
            return None
        return float((p[zone+'_loss_kw_k']+wind*p[zone+'_wind_kw_k_per_kmh'])*(temp-outdoor))
    return {'home_loss_kw':loss('home',home),'garage_loss_kw':loss('garage',garage),
            'exchange_kw':float(p['exchange_kw_k']*(home-garage)) if _valid(home,-30,55) and _valid(garage,-30,55) else None}


def reference_flows(temperature, forcing, circuit_kw):
    """Same forcing and modeled temperatures as the two-zone energy balance.

    CO split is delayed floor delivery, not measured per-circuit flow. Signs
    are positive into the zone for gains; positive outwards for losses.
    """
    outdoor,wind,sun,q=forcing[:4];p=PARAMETERS;a=p['garage_heat_fraction']
    return {**reference_losses(*temperature,outdoor,wind),
            'circuit_kw':float(circuit_kw), 'floor_kw':float(q),
            'home_co_kw':float(q*(1-a)), 'garage_co_kw':float(q*a),
            'fireplace_kw':float(p['fireplace_gain_kw']*forcing[4]) if len(forcing)==5 else 0.,
            **{z+'_solar_kw':float(sun*p[z+'_solar_kw_per_kwm2']) for z in ('home','garage')},
            **{z+'_internal_kw':p[z+'_internal_gain_kw'] for z in ('home','garage')}}


def reference_preview(raw, climate, radiation, end, cutover, minute_heat=None, *, fireplace=None):
    """Bounded latest contiguous trajectory, never an acceptance/forecast result.

    Initialise once from the first observed pair. Subsequent observations are
    comparison only. Missing input/temperature splits the trajectory. The most
    recent comparable endpoint is explicit, never labelled as current sensor data.
    """
    end=aware(end)
    start=max(REFERENCE_FROM,aware(cutover),end-PREVIEW_LOOKBACK)
    _,rows,garage,inputs,_,forcing,valid,_=_reference_inputs(raw,climate,radiation,end,2,start,minute_heat,fireplace)
    result={"state":"INSUFFICIENT_PREVIEW_HISTORY","research_only":True,"actuation":False,
        "window_end_utc":end.isoformat(),"points":[],"max_hours":PREVIEW_HOURS}
    # The latest complete adjacent pair, not a solitary point after a gap.
    last=next((i for i in range(len(rows)-1,0,-1) if valid[i] and valid[i-1]),None)
    if last is None:return result
    first=last-1
    while first>0 and valid[first-1] and last-first<PREVIEW_HOURS*4:first-=1
    temp=np.array([rows[first].room,garage[first]],dtype=float);points=[]
    for i in range(first,last+1):
        if i>first:
            temp=step_two(temp,forcing[i-1],forcing[i],PARAMETERS)
            if not np.isfinite(temp).all() or np.any(temp<-30) or np.any(temp>55):
                return {**result,"state":"UNSTABLE_PREVIEW"}
        point={"slot_start_utc":rows[i].start.isoformat(),"home_actual_c":float(rows[i].room),"garage_actual_c":float(garage[i]),
               "home_model_c":float(temp[0]),"garage_model_c":float(temp[1]),"outdoor_c":float(rows[i].outdoor),"initial":i==first}
        for z in ("home","garage"):
            point[z+"_delta_c"]=None if i==first else point[z+"_actual_c"]-point[z+"_model_c"]
        points.append(point)
    return {**result,"state":"AVAILABLE","points":points,"first_slot_utc":points[0]["slot_start_utc"],
        "last_slot_utc":points[-1]["slot_start_utc"],"latest":{**points[-1],
            "flows":reference_flows(temp,forcing[last],inputs[last])},"duration_hours":(last-first)/4}
