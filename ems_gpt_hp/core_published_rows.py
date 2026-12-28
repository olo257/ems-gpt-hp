"""Independent comparison of the committed flow projection to the linked solve."""
from hashlib import sha256
import json
from .core_replay_archive import _finite, _grid

CONTRACT = "PUBLISHED_FLOW_ROWS_V1"
FIELDS = {
    "soc_start_plan_pct": ("soc_start_pct", 2),
    "soc_end_plan_pct": ("soc_end_pct", 2),
    "planned_buy_kwh": ("grid_charge_kwh", 6),
    "planned_sell_kwh": ("battery_sell_kwh", 6),
    "planned_battery_charge_kwh": ("battery_charge_internal_kwh", 6),
    "planned_battery_discharge_kwh": ("battery_discharge_internal_kwh", 6),
    "planned_pv_to_bat_kwh": ("pv_to_bat_kwh", 6),
}


def row_digest(evidence):
    selected = {k: evidence[k] for k in ("run_id", "optimizer_sha256", "rows")}
    return sha256(json.dumps(selected, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def verify_rows(payload, selected, stamps):
    """Report only the projection captured after commit; not actuals or PPD."""
    if "published_flow_rows" not in payload:
        return "LEGACY_MISSING", []
    m = payload["published_flow_rows"]
    if not isinstance(m, dict) or m.get("contract") != CONTRACT:
        return "INVALID", ["ROW_CONTRACT"]
    if m.get("status") == "UNAVAILABLE":
        return "UNAVAILABLE", []
    if m.get("status") != "AVAILABLE" or selected is None:
        return "INVALID", ["ROW_LINK"]
    try:
        if (m.get("run_id") != payload.get("run_id")
                or m.get("optimizer_sha256") != payload["publication_evidence"]["optimizer_sha256"]
                or m.get("rows_sha256") != row_digest(m)):
            return "INVALID", ["ROW_HASH_OR_IDENTITY"]
        rows = m["rows"]
        if _grid(rows) != stamps:
            return "INVALID", ["ROW_GRID"]
        flows = payload["stages"][selected]["optimizer_result"]["flows"]
        if len(flows) != len(rows):
            return "INVALID", ["ROW_COUNT"]
        problems = set()
        for row, flow in zip(rows, flows):
            if set(row) != {"slot_start_utc", *FIELDS}:
                return "INVALID", ["ROW_FIELDS"]
            for field, (source, precision) in FIELDS.items():
                a, b = row.get(field), flow.get(source)
                hi = 100 if precision == 2 else 10000
                if not _finite(a, 0, hi) or not _finite(b, 0, hi):
                    return "INVALID", ["ROW_NUMERIC"]
                if abs(float(a) - round(float(b), precision)) > 1e-9:
                    problems.add(field.upper())
        return ("MISMATCH" if problems else "MATCH"), sorted(problems)
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return "INVALID", ["ROW_EVIDENCE"]
