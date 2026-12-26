"""Append-only research learning orchestration, with no controller."""
from __future__ import annotations

from collections import Counter
from datetime import datetime

from .data import SLOT
from .learning_data import as_quarters, aware, quarter_at
from .hybrid import calibrate
from .house_pilot import pilot
from .telemetry import quality
from .hourly import Quarter, issue
from .history_seed import QUARTER_SOURCE, QUARTER_SOURCES, FLAG_BRIDGED_SOURCE, LIVE_SOURCE


def evaluate_learning(raw, end, days):
    rows = as_quarters(raw, end, days)
    counts = dict(Counter(r.get("source", LIVE_SOURCE) for r in raw))
    has_recorder=any(counts.get(src) for src in QUARTER_SOURCES)
    origin = ("HA_RECORDER_5MIN_AND_LIVE_MINUTES"
              if has_recorder and counts.get(LIVE_SOURCE)
              else QUARTER_SOURCE if has_recorder
              else "HA_MINUTE_SNAPSHOT_APPROXIMATION")
    room_counts=dict(Counter(r.get("room_source",r.get("source",LIVE_SOURCE)) for r in raw if r.get("room") is not None))
    report = {"flag_bridged_quarters": counts.get(FLAG_BRIDGED_SOURCE,0), "room_history_counts": room_counts, "status": "INSUFFICIENT_HISTORY", "actuation": False, "research_only": True,
              "data_origin": origin, "history_counts": counts, "training_slots": len(rows),
              "physical_status": "NOT_CALIBRATED_NO_IRRADIANCE",
              "hybrid": {"status": "UNAVAILABLE"}, "house_pilot": {}, "quality": quality(rows)}
    # 7 elapsed days to match v0.3 minimum study, not seven valid training days.
    # Gating in calibrate still requires actual stable train and holdout points.
    if len(rows) < 7 * 96:
        return report, rows
    hybrid = calibrate(rows)
    hybrid["data_origin"] = origin
    building = pilot(rows)
    report.update(status="RESEARCH_COMPLETE", hybrid=hybrid, house_pilot=building)
    return report, rows


def evaluate_quarterly(raw, origin):
    """Issue a 48-hour research forecast from UTC quarter-hour history rows."""
    origin = quarter_at(origin)
    source = ("PAST_MEASUREMENTS_WITH_HA_RECORDER"
              if any(r.get("source") in QUARTER_SOURCES for r in raw)
              else "PAST_MEASUREMENTS_ONLY")

    def power(energy):
        return None if energy is None else float(energy) / SLOT.total_seconds() * 3600

    rows = []
    for r in raw:
        start = aware(r["slot_start_utc"])
        if start >= origin:
            continue
        rows.append(Quarter(
            start=start,
            electric_kw=power(r.get("co_electric_kwh")),
            outdoor_c=r.get("outdoor"),
            heat_kw=power(r.get("co_thermal_kwh")),
            inlet_c=r.get("inlet"),
            outlet_c=r.get("outlet"),
            dhw_kw=power(r.get("dhw_electric_kwh")),
            cool_kw=power(r.get("cool_electric_kwh")),
        ))
    if len(rows) < 14 * 96:
        return {"status": "INSUFFICIENT_HISTORY", "steps": [], "training_examples": 0,
                "resolution_minutes": 15, "horizon_hours": 48,
                "actuation": False, "research_only": True, "source": source}
    result = issue(rows, origin)
    result["source"] = source
    count = sum(s["candidate_kwh"] is not None for s in result["steps"])
    result["status"] = ("RESEARCH_COMPLETE" if count == 192 else
                        "RESEARCH_PARTIAL" if count else "INSUFFICIENT_VALID_HISTORY")
    return result
