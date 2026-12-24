"""Versioned shadow forecast; all results have informational-only semantics."""
from __future__ import annotations
from dataclasses import asdict
from datetime import datetime
import math
from .calibration import Calibration
from .data import ForecastInput, validate_sequence, utc_slot
from .physics import ThermalState, advance, bounded

def forecast(model: Calibration, start: ThermalState, rows: list[ForecastInput], *,
             state_at: datetime, comfort_min_c: float = 20, comfort_max_c: float = 24) -> dict:
    validate_sequence(rows, contiguous=True, max_slots=192)
    if utc_slot(state_at) != rows[0].start:
        raise ValueError("initial state timestamp must equal the first quarter")
    if utc_slot(state_at) < utc_slot(model.calibrated_through_utc):
        raise ValueError("forecast predates calibration holdout; future leakage forbidden")
    if model.validation.get("accepted") is not True:
        raise ValueError("calibration not accepted")
    bounded("comfort_min_c", comfort_min_c, 0, 40)
    bounded("comfort_max_c", comfort_max_c, comfort_min_c, 45)
    state, steps = start, []
    for row in rows:
        if row.electric_override_kw is not None:
            electricity_kw, source = row.electric_override_kw, "EXPLICIT_INPUT"
        elif row.mode == "HEAT":
            cop = model.cop.predict(row.outdoor_c, state.water_c, row.heat_into_water_kw) if model.cop else None
            electricity_kw = row.heat_into_water_kw / cop if cop is not None else None
            source = "CALIBRATED_EMPIRICAL_COP" if electricity_kw is not None else "COP_UNAVAILABLE_OR_OUT_OF_DOMAIN"
        elif row.mode == "IDLE":
            electricity_kw, source = model.idle_kw, "CALIBRATED_IDLE" if model.idle_kw is not None else "IDLE_MISSING"
        else:
            electricity_kw, source = None, f"{row.mode}_ELECTRICITY_MISSING"
        result = advance(model.thermal, state, row.weather, row.heat_into_water_kw)
        end = result.state
        electric_kwh = electricity_kw*.25 if electricity_kw is not None else None
        steps.append({"start_utc": row.start.isoformat(), "mode": row.mode, "dt_h": .25,
                      "heat_input_kw": row.heat_into_water_kw, "heat_into_water_kwh": result.heat_into_water_kwh,
                      "heat_to_room_kwh": result.heat_to_room_kwh,
                      "electric_kwh": electric_kwh, "electric_source": source,
                      "effective_cop": (row.heat_into_water_kw/electricity_kw
                                        if row.mode == "HEAT" and electricity_kw and electricity_kw > 0 else None),
                      "room_start_c": state.room_c, "room_end_c": end.room_c,
                      "water_end_c": end.water_c, "mass_end_c": end.mass_c,
                      "comfort_violation": not comfort_min_c <= end.room_c <= comfort_max_c})
        state = end
    missing = sum(s["electric_kwh"] is None for s in steps)
    measured_sum = math.fsum(s["electric_kwh"] for s in steps if s["electric_kwh"] is not None)
    return {"schema_version": 1, "forecast_kind": "CONDITIONAL_THERMAL_SHADOW_ONLY",
            "actuation": False, "data_origin": model.data_origin, "horizon_h": len(steps)*.25,
            "status": "PARTIAL_ELECTRIC_FORECAST" if missing else "COMPLETE",
            "electrical_missing_slots": missing,
            "electric_kwh": None if missing else measured_sum,
            "known_electric_kwh": measured_sum,
            "heat_to_room_kwh": math.fsum(s["heat_to_room_kwh"] for s in steps),
            "comfort_violation_slots": sum(s["comfort_violation"] for s in steps),
            "initial_state": asdict(start), "terminal_state": asdict(state), "steps": steps}
