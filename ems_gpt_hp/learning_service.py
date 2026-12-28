"""Append-only research learning orchestration, with no controller."""
from __future__ import annotations

from collections import Counter

from .learning_data import as_quarters, quarter_at
from .hybrid import calibrate
from .house_pilot import pilot
from .telemetry import quality
from .hourly import issue
from .forecast_inputs import A_MODEL_KIND, inputs, quality as input_quality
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


def evaluate_quarterly(raw, origin, days=None):
    """Issue a 48-hour research forecast; archive metadata remains append-only."""
    origin = quarter_at(origin)
    normalized = inputs(raw, origin)
    q = input_quality(normalized, origin, days=days)
    source = ("PAST_MEASUREMENTS_WITH_HA_RECORDER"
              if any(n.source in QUARTER_SOURCES for n in normalized)
              else "PAST_MEASUREMENTS_ONLY")
    metadata = {"source":source, "model_kind":A_MODEL_KIND, "input_quality":q}
    # Count valid pairs, not merely existing rows. The model still separately
    # requires all 96 context pairs and its original minimum training examples.
    if q["paired_slots"] < 14 * 96:
        return {"status": "INSUFFICIENT_HISTORY", "steps": [], "training_examples": 0,
                "resolution_minutes": 15, "horizon_hours": 48,
                "actuation": False, "research_only": True, **metadata}
    result = issue([n.quarter for n in normalized], origin)
    result.update(metadata)
    count = sum(s["candidate_kwh"] is not None for s in result["steps"])
    result["status"] = ("RESEARCH_COMPLETE" if count == 192 else
                        "RESEARCH_PARTIAL" if count else "INSUFFICIENT_VALID_HISTORY")
    return result
