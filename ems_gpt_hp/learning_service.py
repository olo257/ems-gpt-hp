"""Append-only research learning orchestration, with no controller."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from .learning_data import as_quarters, aware, hour_at, quarter_at
from .hybrid import calibrate
from .house_pilot import pilot
from .telemetry import quality
from .hourly import Hour, issue

def evaluate_learning(raw,end,days):
    rows=as_quarters(raw,end,days)
    report={"status":"INSUFFICIENT_HISTORY","actuation":False,"research_only":True,
            "data_origin":"HA_MINUTE_SNAPSHOT_APPROXIMATION","training_slots":len(rows),
            "physical_status":"NOT_CALIBRATED_NO_IRRADIANCE","hybrid":{"status":"UNAVAILABLE"},
            "house_pilot":{},"quality":quality(rows)}
    # 7 elapsed days to match v0.3 minimum study, not seven valid training days.
    # Gating in calibrate still requires actual stable train and holdout points.
    if len(rows)<7*96:
        return report,rows
    hybrid=calibrate(rows)
    # Same algorithms, distinct provenance from offline Recorder summaries.
    hybrid["data_origin"]="HA_MINUTE_SNAPSHOT_APPROXIMATION"
    building=pilot(rows)
    report.update(status="RESEARCH_COMPLETE",hybrid=hybrid,house_pilot=building)
    return report,rows

def evaluate_hourly(raw,origin):
    origin=hour_at(origin)
    rows=[Hour(aware(r["hour_start_utc"]),r["co_electric_kwh"],r["outdoor_c"],
               heat_kw=r["co_thermal_kwh"],outlet_c=r["supply_c"],dhw_kw=r["dhw_electric_kwh"],
               cool_kw=r["cool_electric_kwh"]) for r in raw if aware(r["hour_start_utc"])<origin]
    if len(rows)<14*24:
        return {"status":"INSUFFICIENT_HISTORY","steps":[],"training_examples":0,"actuation":False}
    result=issue(rows,origin)
    count=sum(s["candidate_kwh"] is not None for s in result["steps"])
    result["status"]="RESEARCH_COMPLETE" if count==48 else "RESEARCH_PARTIAL" if count else "INSUFFICIENT_VALID_HISTORY"
    return result
