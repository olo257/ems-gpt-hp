"""Read-only, bounded 7-day diagnostics from immutable settlement V1 evidence.

Comparison is on identical *observed* quarters, not a counterfactual, invoice,
unrestricted optimizer replay, or proof of a causal economic saving.
"""
from collections import Counter
from datetime import datetime, time as wall_time, timedelta, timezone
from math import fsum
import time

from .core_replay_archive import _strict_json
from .core_settlement import (
    ARCHIVE, CONTRACT, LAG, SLOTS, settlement_supported, MONEY_METHOD, RECOVERED_METHOD,
    economic_quality, recovered_economics, recovered_totals, PROCESSES, Q, Missing, digest,
    need, number, same, coverage_stamps, classify_coverage, classify_daily_coverage,
)
from .learning_store import Store
from .weather_shadow import now, sql, utc, read_utc

ANALYSIS_CONTRACT = "CORE_SETTLEMENT_ANALYSIS_V1"
WINDOW = timedelta(days=7)
EXPECTED = 672
PAGE = 96
MAX_ROW_BYTES = 64 * 1024
MAX_BYTES = 16 * 1024 * 1024
INTERVAL = 900
BUDGET_SECONDS = 12
ORIGINS = frozenset(("AUTO", "MANUAL_FORCE_ON", "MANUAL_BLOCK", "EXTERNAL_MANUAL"))
OBSERVATIONS = ("RUNNING", "IDLE_OR_DISCONNECTED", None)


def end_at(t):
    t = utc(t) - LAG
    return t.replace(minute=t.minute // 15 * 15, second=0, microsecond=0)


def window_grid(start, end):
    start, end = utc(start), utc(end)
    need(end - start == WINDOW and start.minute % 15 == start.second == start.microsecond == 0,
         "INVALID_ANALYSIS_WINDOW")
    return [start + i * Q for i in range(EXPECTED)]


def read_metric(row):
    """Validate persisted identity and hash before projecting bounded metrics.

    Conditioning forecast in Core 0.41.8 excludes DHW (already in base load).
    Read archived heat/cool minute channels, not the combined HP estimate.
    """
    raw = row["evidence_json"]
    need(type(raw) is str and len(raw.encode()) <= MAX_ROW_BYTES, "ANALYSIS_ROW_LIMIT")
    e = _strict_json(raw.encode())
    need(e["contract"] == CONTRACT and e["method"] in (MONEY_METHOD,RECOVERED_METHOD) and
         settlement_supported(e["core_version"]) and e["actuation"] is False and
         digest(e) == row["evidence_sha256"], "ARCHIVE_INTEGRITY")
    s = utc(datetime.fromisoformat(e["slot_start_utc"]))
    need(s == read_utc(row["slot_start_utc"]) and
         s.strftime("%Y%m%dT%H%MZ") == e["slot_id"] and
         all(e[k] == row[k] for k in ("slot_id", "plan_run_id", "ppd_run_id", "attempt_id")),
         "ARCHIVE_IDENTITY")
    need(s.minute % 15 == s.second == s.microsecond == 0, "ARCHIVE_IDENTITY")
    a, p, samples, ppd = e["actual"], e["plan"], e["minute_samples"], e["ppd"]
    need(type(samples) is list and len(samples) == 15 and
         set(ppd) == PROCESSES, "ARCHIVE_EVIDENCE")
    bins = [int(number(m["second_in_slot"], 0, 899.999999) // 60) for m in samples]
    need(bins == list(range(15)), "ARCHIVE_EVIDENCE")
    def channel(k):
        return fsum(number(m[k], 0, 1000000) for m in samples) / 60000
    heat, cool, dhw = (channel(k) for k in
                       ("hp_heat_consumption_w", "hp_cool_consumption_w", "dhw_power_w"))
    need(same(heat + cool + dhw, number(a["hp_electric_kwh"]), 1e-8), "ARCHIVE_ENERGY")
    imp, exp, pi, pe = (number(v) for v in
                        (a["import_kwh"], a["export_kwh"], p["import_kwh"], p["export_kwh"]))
    buy, sell = (number(e[k], -1000, 1000) for k in ("buy_pln_kwh", "sell_pln_kwh"))
    grid = [number(m["grid_power_w"], -1000000, 1000000) for m in samples]
    pv = channel("pv_power_w")
    soc_end = number(samples[-1]["soc_pct"], 0, 100)
    need(same(imp, fsum(max(0, v) for v in grid) / 60000, 1e-8) and
         same(exp, fsum(max(0, -v) for v in grid) / 60000, 1e-8) and
         same(pv, number(a["pv_kwh"]), 1e-8) and same(soc_end, number(a["last_soc_pct"], 0, 100)),
         "ARCHIVE_ENERGY")
    need(all(same(number(m["rce_buy_pln_kwh"], -1000, 1000), buy) and
             same(number(m["rce_sell_pln_kwh"], -1000, 1000), sell) for m in samples),
         "ARCHIVE_PRICE")
    observed_net, planned_net = imp * buy - exp * sell, pi * buy - pe * sell
    import_delta, export_effect = (imp - pi) * buy, -(exp - pe) * sell
    need(same(observed_net, number(a["net_pln"], -1e8, 1e8), 1e-8) and
         same(planned_net, number(p["net_pln"], -1e8, 1e8), 1e-8) and
         same(observed_net - planned_net, number(e["net_delta_pln"], -1e8, 1e8), 1e-8),
         "ARCHIVE_MONEY")
    quality,recovered_minutes=economic_quality(e)
    ppd_flags = {}
    for name, process in ppd.items():
        need(process["origin"] in ORIGINS and process["observed"] in OBSERVATIONS and
             process["planned"] in ("ON", "OFF") and process["effective"] in ("ON", "OFF"),
             "ARCHIVE_PPD")
        ppd_flags[name] = (
            process["origin"] != "AUTO",
            process["planned"] != process["effective"],
            process["observed"] is None,
            process["effective"] == "OFF" and process["observed"] == "RUNNING",
        )
    return dict(stamp=s, core_version=e["core_version"], quality=quality, recovered_minutes=recovered_minutes,
                **recovered_economics(e,row.get("archived_at_utc")), observed_net_pln=observed_net,
                planned_net_pln=planned_net, import_delta_pln=import_delta,
                export_effect_pln=export_effect, net_delta_pln=import_delta + export_effect,
                observed_import_kwh=imp, observed_export_kwh=exp,
                planned_import_kwh=pi, planned_export_kwh=pe,
                conditioning_actual_kwh=heat + cool,
                conditioning_forecast_kwh=number(p["hp_forecast_kwh"]),
                dhw_actual_kwh=dhw, pv_actual_kwh=pv,
                pv_forecast_kwh=number(p["pv_kwh"]),
                soc_end_error_pct=soc_end - number(p["last_soc_pct"], 0, 100),
                manual=any(f[0] for f in ppd_flags.values()),
                effective_changed=any(f[1] for f in ppd_flags.values()), ppd_flags=ppd_flags)


SUM_FIELDS = (
    "observed_net_pln", "planned_net_pln", "import_delta_pln", "export_effect_pln", "net_delta_pln",
    "observed_import_kwh", "observed_export_kwh", "planned_import_kwh", "planned_export_kwh",
    "conditioning_actual_kwh", "conditioning_forecast_kwh", "dhw_actual_kwh",
    "pv_actual_kwh", "pv_forecast_kwh",
)


def paired_error(rows, name):
    diffs = [r[name + "_actual_kwh"] - r[name + "_forecast_kwh"] for r in rows]
    if not diffs:
        return None
    absolute = fsum(abs(d) for d in diffs)
    actual = fsum(r[name + "_actual_kwh"] for r in rows)
    return dict(paired_slots=len(diffs), mae_kwh=absolute / len(diffs),
                bias_kwh=fsum(diffs) / len(diffs), total_error_kwh=fsum(diffs),
                wape_pct=100 * absolute / actual if actual > 0 else None)


def coverage(rows, expected):
    n = len(rows)
    need(0 <= n <= expected, "INVALID_ANALYSIS_COVERAGE")
    return dict(expected_slots=expected, accepted_slots=n, missing_slots=expected - n,
                coverage_pct=100 * n / expected if expected else None,
                live_slots=sum(r.get("quality","LIVE")=="LIVE" for r in rows),
                recovered_slots=sum(r.get("quality")=="RECOVERED" for r in rows),
                recovered_minutes=sum(r.get("recovered_minutes",0) for r in rows),
                complete_window=expected > 0 and n == expected)


def totals(rows):
    if not rows:
        return {}
    out = {k: fsum(r[k] for r in rows) for k in SUM_FIELDS}
    return dict(out, **recovered_totals(rows), conditioning_error=paired_error(rows, "conditioning"),
                pv_error=paired_error(rows, "pv"),
                soc_end_mae_pct=fsum(abs(r["soc_end_error_pct"]) for r in rows) / len(rows),
                soc_end_bias_pct=fsum(r["soc_end_error_pct"] for r in rows) / len(rows),
                manual_slots=sum(r["manual"] for r in rows),
                changed_effective_slots=sum(r["effective_changed"] for r in rows))


def summarize_window(rows, start, end, zone):
    grid = window_grid(start, end)
    stamps = [r["stamp"] for r in rows]
    need(stamps == sorted(set(stamps)) and set(stamps) <= set(grid), "INVALID_ANALYSIS_COVERAGE")
    expected = Counter(s.astimezone(zone).date() for s in grid)
    by_day = {d: [] for d in expected}
    for r in rows:
        by_day[r["stamp"].astimezone(zone).date()].append(r)
    days = []
    for day, n in sorted(expected.items()):
        left = datetime.combine(day, wall_time.min, zone).astimezone(timezone.utc)
        right = datetime.combine(day + timedelta(days=1), wall_time.min, zone).astimezone(timezone.utc)
        full_day_slots = int((right - left) / Q)
        subset = by_day[day]
        days.append(dict(local_day=day.isoformat(), full_local_day_slots=full_day_slots,
                         partial_local_day=n != full_day_slots, **coverage(subset, n), **totals(subset)))
    groups = {}
    for name, manual in (("auto_origin_only", False), ("any_manual_origin", True)):
        subset = [r for r in rows if r["manual"] == manual]
        groups[name] = dict(accepted_slots=len(subset), **totals(subset))
    per_process = {name: dict(
        manual_observations=sum(r["ppd_flags"][name][0] for r in rows),
        effective_changes=sum(r["ppd_flags"][name][1] for r in rows),
        unknown_observations=sum(r["ppd_flags"][name][2] for r in rows),
        off_running_observations=sum(r["ppd_flags"][name][3] for r in rows))
        for name in sorted(PROCESSES)} if rows else {}
    return dict(window_start_utc=start, window_end_utc=end, timezone=zone.key,
                **coverage(rows, EXPECTED), **totals(rows), days=days, groups=groups,
                ppd_processes=per_process, core_versions=dict(Counter(r["core_version"] for r in rows)))


class SettlementAnalysisStore(Store):
    """SELECT only, existing archive, one consistent snapshot, bounded raw pages."""
    def read_window(self, start, end, zone, stop, *, monotonic=time.monotonic, rejections=None):
        window_grid(start, end)
        rows, after, seen_bytes = [], start - Q, 0
        deadline = monotonic() + BUDGET_SECONDS
        def budget():
            need(not stop.is_set() and monotonic() < deadline, "ANALYSIS_BUDGET")
        with self.connection() as conn, conn.cursor() as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            # Primary-key pagination. Do not select arbitrarily large JSON blobs.
            while True:
                budget()
                c.execute(f"""SELECT slot_start_utc,slot_id,plan_run_id,ppd_run_id,attempt_id,evidence_sha256,archived_at_utc,
                    CASE WHEN OCTET_LENGTH(evidence_json)<=%s THEN evidence_json ELSE NULL END AS evidence_json
                    FROM {ARCHIVE} WHERE slot_start_utc>=%s AND slot_start_utc<%s
                    AND slot_start_utc>%s ORDER BY slot_start_utc LIMIT %s""",
                    (MAX_ROW_BYTES, sql(start), sql(end), sql(after), PAGE))
                page = list(c.fetchall())
                budget()
                need(len(page) <= PAGE and len(rows) + len(page) <= EXPECTED, "ANALYSIS_ROW_LIMIT")
                for r in page:
                    budget()
                    raw = r["evidence_json"]
                    need(type(raw) is str, "ANALYSIS_ROW_LIMIT")
                    seen_bytes += len(raw.encode())
                    need(seen_bytes <= MAX_BYTES, "ANALYSIS_BYTE_LIMIT")
                    metric = read_metric(r)
                    need(after < metric["stamp"] < end and start <= metric["stamp"],
                         "INVALID_ANALYSIS_COVERAGE")
                    rows.append(metric)
                    after = metric["stamp"]
                if len(page) < PAGE:
                    break
            if rejections is not None:
                budget()
                headers = coverage_stamps(c, SLOTS, start, end)
        budget()
        result = summarize_window(rows, start, end, zone)
        if rejections is not None:
            # Use these verified archive rows as the accepted set for both views.
            archived = {r["stamp"] for r in rows}
            result["collector_coverage"] = classify_coverage(start, end, headers, archived, rejections)
            result["collector_coverage_days"] = classify_daily_coverage(start, end, headers, archived, rejections, zone)
        budget()
        return dict(result, evidence_bytes=seen_bytes)


class SettlementAnalysisWorker:
    def __init__(self, enabled, store, status, stop, zone, *, settlement_snapshot, clock=now, monotonic=time.monotonic):
        self.enabled, self.store, self.status, self.stop, self.zone = enabled, store, status, stop, zone
        self.settlement_snapshot = settlement_snapshot
        self.clock, self.monotonic, self.last_window_end = clock, monotonic, None
        self.publish(dict(state="WAITING" if enabled else "DISABLED"))

    def publish(self, report):
        self.status.update(core_settlement_analysis=dict(contract=ANALYSIS_CONTRACT,
            research_only=True, actuation=False, invoice="NOT_VALIDATED", savings="NOT_VALIDATED",
            comparison="COMMON_OBSERVED_QUARTERS_NOT_CAUSAL", **report))

    def tick(self):
        at = utc(self.clock())
        if not self.enabled or self.stop.is_set():
            return
        end = end_at(at)
        if self.last_window_end is not None and end <= self.last_window_end:
            return
        settlement = self.settlement_snapshot()
        if settlement is None:
            return
        start, collected_end, collector_checked_at, rejections = settlement
        if collected_end != end or start != end - WINDOW:
            return
        self.last_window_end = end
        t = self.monotonic()
        try:
            result = self.store.read_window(start, end, self.zone, self.stop,
                monotonic=self.monotonic, rejections=rejections)
            state = "COMPLETE" if result["complete_window"] else "PARTIAL" if result["accepted_slots"] else "NO_DATA"
            self.publish(dict(state=state, checked_at_utc=at, collector_checked_at_utc=collector_checked_at,
                              elapsed_ms=round((self.monotonic()-t)*1000, 1), **result))
        except Missing as exc:
            self.publish(dict(state="UNAVAILABLE", checked_at_utc=at, reason=str(exc)))
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            self.publish(dict(state="UNAVAILABLE", checked_at_utc=at, reason="INVALID_ARCHIVE_EVIDENCE"))
        except Exception as exc:
            code = getattr(exc, "args", (None,))[0] if getattr(exc, "args", ()) else None
            self.publish(dict(state="RETRYING", checked_at_utc=at,
                reason="SCHEMA_OR_GRANTS" if code in (1044,1142,1146,1356,1449) else "SQL_READ_ERROR"))

    def loop(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(30 if self.enabled else 60)
