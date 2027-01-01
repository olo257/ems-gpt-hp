"""Frozen two-zone reference V2: separate conditional hindcast, never a fit/controller."""
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from types import MappingProxyType
from .garage_thermal import _valid, _score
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


def evaluate_reference(raw, climate, radiation, end, days, cutover, minute_heat=None, *, fireplace=None):
    """Only new measured two-zone data; no fitting, no gap fill, no acceptance.

    Compare against persistence using full non-overlapping 6/12/24h blocks.
    Fixed parameters are never presented as calibrated or offered to a planner.
    """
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
    pairs = sum(a and b for a,b in zip(valid,valid[1:]))
    fp = fireplace.metadata() if enabled else None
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
