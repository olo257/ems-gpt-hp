"""Read-only, schema-v1 evidence checks; not a replay of the selected plan.

Each successful optimizer call is checked against its own bound inputs.
Neither the last successful call nor the cheapest call is assumed published.
No actual energy, savings, solver optimality or build identity is inferred.
"""
from collections import Counter
from datetime import timedelta
import math
import time
import zlib

from .core_replay_archive import _finite, _grid, _strict_json, _stage, _inspect_payload
from .weather_shadow import now, utc, read_utc
from .core_publication_evidence import linked_entry, runtime_status
from .core_published_rows import verify_rows

CONTRACT = "CORE_V1_FLOW_AUDIT_3"
EPS = 1e-5
PAGE = 2
INTERVAL = 60
CYCLE_INTERVAL = 24 * 3600
BUDGET = 5


class Missing(ValueError):
    pass


def number(value, lo=0, hi=10000):
    if not _finite(value, lo, hi):
        raise Missing("NUMERIC_EVIDENCE")
    return float(value)


def boolean(value):
    # Core strict_database_bool supports actual SQL TINYINT and JSON bool.
    if type(value) is bool or type(value) is int and value in (0, 1):
        return bool(value)
    raise Missing("BOOLEAN_EVIDENCE")


def vector(inputs, key, n, optional=False):
    v = inputs.get(key)
    if optional and key in inputs and v is None:
        return None
    if not isinstance(v, list) or len(v) != n:
        raise Missing("SOC_VECTOR")
    return [number(x, 0, 100) for x in v]


def audit_call(entry, corrected, stamps):
    """Return bounded codes, not values or raw household data."""
    errors = set()

    def check(condition, code):
        if not condition:
            errors.add(code)

    def near(a, b, code, tol=EPS):
        check(abs(a-b) <= tol, code)

    try:
        p = entry["optimizer_inputs"]
        result = entry["optimizer_result"]
        if not isinstance(p, dict) or not isinstance(result, dict):
            raise Missing("OPTIMIZER_CONTRACT")
        rows, flows = p["rows"], result["flows"]
        if not isinstance(flows, list):
            raise Missing("OPTIMIZER_FLOWS")
        if _grid(rows) != stamps or len(flows) != len(stamps):
            raise Missing("OPTIMIZER_GRID")
        n = len(rows)
        capacity = number(p.get("capacity_kwh"), .01)
        eta_c, eta_d = (number(p.get(k), .01, 1) for k in ("eta_c", "eta_d"))
        max_power = number(p.get("max_power_kw"), .01, 1000)
        grid_kw = number(p.get("max_grid_import_kw"), 0, 1000)
        if number(p.get("slot_minutes"), 1, 60) != 15:
            raise Missing("UNSUPPORTED_SLOT_LENGTH")
        step = number(p.get("soc_step_pct"), .05, 100)
        reserve = number(p.get("reserve_pct"), 0, 100)
        max_soc = number(p.get("max_soc_pct"), reserve, 100)
        initial = number(p.get("initial_soc_pct"), 0, 100)
        terminal = number(p.get("terminal_soc_pct"), 0, 100)
        degradation = number(p.get("degradation"), -1000, 1000)
        margin = number(p.get("min_margin"), -1000, 1000)
        allowed_sales = boolean(p.get("battery_sales_enabled"))
        allow_shortfall = boolean(p.get("allow_terminal_shortfall"))
        floors = vector(p, "sale_floor_pct", n)
        required = vector(p, "required_soc_pcts", n, optional=True)
        last_unit = math.floor(max_soc/step + 1e-9)
        previous = min(last_unit, math.floor(initial/step + 1e-9))*step
        costs = []
        for i, (row, original, f) in enumerate(zip(rows, corrected, flows)):
            if not isinstance(f, dict):
                raise Missing("MISSING_FLOW")
            energy_fields = ("forecast_pv_total_kwh", "forecast_load_kwh",
                             "forecast_heat_pump_load_kwh", "price_buy_pln_kwh", "price_sell_pln_kwh")
            values = [number(row.get(k), -1000 if k.startswith("price_") else 0, 1000)
                      for k in energy_fields]
            for k, v in zip(energy_fields, values):
                near(v, number(original.get(k), -1000 if k.startswith("price_") else 0, 1000),
                     "CHANGED_ENERGY_INPUT")
            pv, native, hp, buy_price, sell_price = values
            load = native + hp
            buy, sale = boolean(row.get("buy_window")), boolean(row.get("sale_window"))
            a, b = (number(f.get(k), 0, 100) for k in ("soc_start_pct", "soc_end_pct"))
            pc, gc, gl, bl, bs, dc, cc, pe, cu = (number(f.get(k)) for k in (
                "pv_to_bat_kwh", "grid_charge_kwh", "grid_load_kwh", "battery_to_load_kwh",
                "battery_sell_kwh", "battery_discharge_internal_kwh", "battery_charge_internal_kwh",
                "pv_export_kwh", "pv_curtail_kwh"))
            near(number(f.get("pv_kwh")), pv, "PV_INPUT")
            near(number(f.get("load_kwh")), load, "LOAD_INPUT")
            direct = min(pv, load)
            near(direct+pc+pe+cu, pv, "PV_BALANCE")
            near(direct+gl+bl, load, "LOAD_BALANCE")
            near((pc+gc)*eta_c, cc, "CHARGE_EFFICIENCY")
            near(dc*eta_d, bl+bs, "DISCHARGE_EFFICIENCY")
            near((b-a)*capacity/100, cc-dc, "SOC_ENERGY_BALANCE")
            near(a, previous, "SOC_CONTINUITY")
            previous = b
            check(not (cc > EPS and dc > EPS), "SIMULTANEOUS_CHARGE_DISCHARGE")
            check(pc+gc <= max_power/4+EPS and bl+bs <= max_power/4+EPS, "BATTERY_POWER")
            check(gc+gl <= grid_kw/4+EPS, "GRID_IMPORT_LIMIT")
            check(b <= max_soc+EPS, "SOC_MAX")
            # Permit an initially low SOC, but not further discharge below the
            # quantized start or technical reserve. Check the actual per-call
            # required vector, not a fictional reserve on each early slot.
            check(b+EPS >= min(a, math.ceil(reserve/step-1e-9)*step), "SOC_RESERVE")
            if required is not None:
                check(b+EPS >= required[i], "SOC_REQUIRED")
            check(gc <= EPS or buy and not sale, "BUY_WINDOW")
            check(bs <= EPS or allowed_sales and sale and sell_price > 0, "SALE_WINDOW_OR_PRICE")
            check(bs <= EPS or b+EPS >= max(reserve, floors[i]), "SALE_FLOOR")
            check(pe <= EPS or sell_price > 0, "PV_EXPORT_NONPOSITIVE")
            cost = (gc+gl)*buy_price - (pe+bs)*sell_price + bl*degradation + bs*(degradation+margin)
            near(number(f.get("slot_cost_pln"), -1e7, 1e7), cost, "SLOT_OBJECTIVE")
            costs.append(cost)
        if not allow_shortfall:
            target = min(last_unit, max(math.ceil(reserve/step-1e-9),
                                        math.ceil(terminal/step-1e-9)))*step
            check(previous+EPS >= target, "TERMINAL_SOC")
        near(number(result.get("objective_pln"), -1e8, 1e8), math.fsum(costs),
             "HORIZON_OBJECTIVE", EPS*n+1e-6)
    except (Missing, ValueError, TypeError, KeyError, OverflowError):
        return "INCOMPLETE_EVIDENCE", ["OPTIMIZER_CONTRACT_MISSING"]
    return ("VIOLATION" if errors else "CHECKS_PASSED"), sorted(errors)


def audit_trace(raw, attempt, run, *, include_metadata=False):
    try:
        p = _strict_json(raw)
    except (ValueError, UnicodeError, RecursionError):
        p = None
    quality = _inspect_payload(p, attempt, run)
    if quality["trace_quality"] != "INPUT_EVIDENCE_PRESENT":
        return {"outcome": "INCOMPLETE_EVIDENCE", "calls": {}, "reasons": {quality["reason"]: 1},
                "publication": "TRACE_INCOMPLETE", "runtime": "TRACE_INCOMPLETE",
                "flow_rows": "TRACE_INCOMPLETE", "row_reasons": []}
    corrected = _stage(p["stages"], "HP_ENERGY_INPUT")["rows"]
    stamps = _grid(corrected)
    states, reasons = Counter(), Counter()
    link, selected = linked_entry(p,len(stamps))
    row_state, row_reasons = verify_rows(p, selected, stamps)
    selected_outcome = None
    for index,entry in enumerate(p["stages"]):
        if entry.get("status") != "OK" or not ("optimizer_inputs" in entry or "optimizer_result" in entry):
            continue
        outcome, codes = audit_call(entry, corrected, stamps)
        states[outcome] += 1
        reasons.update(codes)
        if index == selected: selected_outcome = outcome
    outcome = ("VIOLATION" if states["VIOLATION"] else
               "INCOMPLETE_EVIDENCE" if states["INCOMPLETE_EVIDENCE"] or not states["CHECKS_PASSED"] else
               "CHECKS_PASSED")
    if link == "LINKED":
        link = "LINKED_"+(selected_outcome or "INCOMPLETE_EVIDENCE")
    report = {"outcome": outcome, "calls": dict(states), "reasons": dict(reasons),
            "publication": link, "runtime": runtime_status(p),
            "flow_rows": row_state, "row_reasons": row_reasons}
    if include_metadata:
        if report["runtime"] == "DECLARED_FINGERPRINT":
            runtime = p["runtime_provenance"]
            report.update(core_version=runtime["app_version"], backend=runtime["backend"],
                source_sha256=runtime["python_source_sha256"], solver_sha256=runtime["solver_artifact_sha256"],
                kernel_sha256=runtime.get("native_kernel_sha256"))
        if report["publication"].startswith("LINKED_"):
            marker = p["publication_evidence"]
            report.update(optimizer_stage=marker["optimizer_stage"], optimizer_sequence=marker["optimizer_sequence"],
                published_slots=marker["published_slots"])
    return report


class AuditWorker:
    """Bounded, rolling read-only audit. Restart repeats a cycle, no DB writes."""
    def __init__(self, enabled, store, status, stop, *, clock=now, monotonic=time.monotonic):
        self.enabled, self.store, self.status, self.stop = enabled, store, status, stop
        self.clock, self.monotonic = clock, monotonic
        self.next = None
        self.upper = self.cursor = None
        self.trace_states, self.call_states, self.reasons = Counter(), Counter(), Counter()
        self.publications, self.runtimes, self.flow_rows = Counter(), Counter(), Counter()
        self.latest_next = self.latest_key = None
        self.info = dict(state="WAITING" if enabled else "DISABLED", contract=CONTRACT,
            scope="OPTIMIZER_CALLS_PUBLICATION_LINK_AND_COMMITTED_FLOWS", full_replay_status="NOT_VALIDATED", actuation=False,
            checked=0, expected=None, checked_at_utc=None, started_at_utc=None,
            outcomes={}, calls={}, reasons={}, publications={}, runtimes={}, flow_rows={}, latest={"state":"WAITING" if enabled else "DISABLED"}, error_code=None)
        self.publish()

    def publish(self, **kw):
        self.info.update(kw)
        self.status.update(core_trace_audit=dict(self.info))

    def report(self, attempt, run, *, include_metadata=False):
        try:
            raw = self.store.read_verified(attempt)
            if raw is None:
                raise ValueError("archive unavailable or invalid envelope")
            from hashlib import sha256
            key=(attempt,run,sha256(raw).hexdigest())
            cache=getattr(self,"_report_cache",None)
            if cache is None:self._report_cache=cache={}
            if key in cache:return cache[key]
            report=audit_trace(raw, attempt, run, include_metadata=True)
            if len(cache)>=4:cache.pop(next(iter(cache)))
            cache[key]=report
            return report
        except (ValueError, EOFError, OSError, zlib.error, RecursionError):
            return dict(outcome="INTEGRITY_ERROR", calls={}, reasons={"ARCHIVE_INTEGRITY":1},
                        publication="INTEGRITY_ERROR", runtime="INTEGRITY_ERROR",
                        flow_rows="INTEGRITY_ERROR", row_reasons=[])

    def tick_latest(self, t):
        if self.latest_next is not None and t < self.latest_next:
            return
        self.latest_next = t + timedelta(seconds=INTERVAL)
        try:
            candidate = self.store.audit_latest()
            if candidate is None:
                self.latest_key = None
                self.publish(latest={"state":"EMPTY"})
                return
            key, attempt, run = candidate
            if key == self.latest_key and self.info["latest"].get("state") == "CHECKED":
                return  # immutable archive: no repeated decompression
            report = self.report(attempt, run, include_metadata=True)
            summary = dict(state="CHECKED", archived_at_utc=read_utc(key[0]), checked_at_utc=utc(self.clock()),
                           **report)
            self.latest_key = key
            self.publish(latest=summary)
        except Exception:
            self.latest_key = None
            self.publish(latest={"state":"RETRYING","error_code":"CORE_LATEST_AUDIT_ERROR"})

    def tick(self):
        if not self.enabled or self.stop.is_set():
            return
        t = utc(self.clock())
        self.tick_latest(t)
        if self.next is not None and t < self.next:
            return
        self.next = t+timedelta(seconds=INTERVAL)
        start = self.monotonic()
        try:
            if self.upper is None:
                self.upper, expected = self.store.audit_window()
                self.cursor = None
                self.trace_states.clear(); self.call_states.clear(); self.reasons.clear()
                self.publications.clear(); self.runtimes.clear(); self.flow_rows.clear()
                self.publish(state="SCANNING", expected=expected, checked=0, outcomes={}, calls={}, reasons={}, publications={}, runtimes={}, flow_rows={},
                             started_at_utc=t, error_code=None)
            candidates = self.store.audit_page(self.upper, self.cursor, PAGE) if self.upper else []
            done = True
            for index, (key, attempt, run) in enumerate(candidates):
                if self.stop.is_set() or index and self.monotonic()-start >= BUDGET:
                    done = False
                    break
                report = self.report(attempt, run)
                self.trace_states[report["outcome"]] += 1
                self.call_states.update(report["calls"])
                self.reasons.update(report["reasons"])
                self.publications[report["publication"]] += 1
                self.runtimes[report["runtime"]] += 1
                self.flow_rows[report["flow_rows"]] += 1
                self.cursor = key
            checked = sum(self.trace_states.values())
            complete = done and len(candidates) < PAGE
            state = "SCANNING"
            if complete:
                state = "CYCLE_COMPLETE" if checked == self.info["expected"] else "COVERAGE_CHANGED"
                self.upper = self.cursor = None
                self.next = utc(self.clock())+timedelta(seconds=CYCLE_INTERVAL if state == "CYCLE_COMPLETE" else INTERVAL)
                if checked == 0:
                    state = "EMPTY"
                    self.next = utc(self.clock())+timedelta(seconds=INTERVAL)
            self.publish(state=state, checked=checked, outcomes=dict(self.trace_states), calls=dict(self.call_states),
                         reasons=dict(self.reasons), publications=dict(self.publications),runtimes=dict(self.runtimes), flow_rows=dict(self.flow_rows), checked_at_utc=utc(self.clock()), error_code=None)
        except Exception:
            # Retry same cursor; no raw data, exceptions or addresses in status.
            self.publish(state="RETRYING", checked=sum(self.trace_states.values()),
                outcomes=dict(self.trace_states), calls=dict(self.call_states), reasons=dict(self.reasons),
                publications=dict(self.publications), runtimes=dict(self.runtimes), flow_rows=dict(self.flow_rows), error_code="CORE_AUDIT_SQL_OR_DATA_ERROR")

    def loop(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(15 if self.enabled else 60)

