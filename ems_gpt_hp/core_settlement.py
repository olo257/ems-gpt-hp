"""Reconcile immutable Core forecast evidence with closed, observed quarters.

The cost is a minute-sampled energy estimate at recorded PSE tariff, not a
supplier invoice or counterfactual saving. PPD evidence is final at closure;
ON is eligibility, not proof of dispatch. No direct Core-table access/writes.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
import re
import time

from .core_replay_archive import _grid, _id, _stage, _strict_json, _inspect_payload, ReplayArchive, TABLE
from .core_publication_evidence import linked_entry, runtime_status
from .core_published_rows import verify_rows, FIELDS
from .core_trace_audit import audit_call
# Settlement only: accept any stable release at or above the earliest
# validated V1 producer. All evidence checks remain mandatory independently.
SETTLEMENT_MIN_CORE = (0, 41, 8)


def settlement_supported(version):
    if not isinstance(version, str) or len(version) > 24:
        return False
    if re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version) is None:
        return False
    return tuple(map(int, version.split("."))) >= SETTLEMENT_MIN_CORE

from .learning_store import Store
from .weather_shadow import now, sql, utc, read_utc

CONTRACT = "CORE_CLOSED_SETTLEMENT_V1"
SLOTS = "ems_gpt_hp_settlement_slots_v1"
SAMPLES = "ems_gpt_hp_settlement_samples_v1"
PPD = "ems_gpt_hp_settlement_ppd_v1"
ARCHIVE = "ems_gpt_hp_core_settlement_v1"
Q = timedelta(minutes=15)
PROCESSES = frozenset(("BATTERY_IMPORT", "SELL_BAT", "SELL_PV", "PV_CWU", "PV_EV", "HP_HEAT_DHW"))
NUMERIC = ("grid_power_w", "pv_power_w", "load_power_w", "battery_charge_power_w",
           "battery_discharge_power_w", "soc_pct", "hp_heat_consumption_w",
           "dhw_power_w", "hp_cool_consumption_w", "rce_buy_pln_kwh", "rce_sell_pln_kwh")
# The separate Recorder research archive does not recover tariff fields.
RESEARCH_NUMERIC = NUMERIC[:-2]
RESEARCH_INCOMPLETE_SQL = "(" + " OR ".join(k+" IS NULL" for k in RESEARCH_NUMERIC) + ") AS incomplete"
PAGE = 4
RECOVERY_PAGE = 8
AUDIT_PAGE = 2
RETRY_SAME_EVIDENCE = timedelta(minutes=15)
FULL_RECHECK = timedelta(hours=6)
RECOVERY_REASONS = frozenset(("MISSING_NUMERIC", "MINUTE_COVERAGE", "RECORDER_BATTERY_MODE", "RECORDER_READ_UNAVAILABLE"))
# Permanent relative to the current immutable evidence/contract, not forever.
PERMANENT_REASONS = frozenset(("UNSUPPORTED_CORE", "FORECAST_CHANGED", "DUPLICATE_MINUTE",
    "COMMITTED_FLOW_CHANGED", "PLAN_PRICE_CHANGED", "SAMPLED_PRICE_CHANGED", "MID_SLOT_PLAN_OR_PPD",
    "UNVERIFIED_TARIFF", "IMMUTABLE_CONFLICT"))
LOOKBACK = timedelta(hours=168)
LAG = timedelta(minutes=5)
INTERVAL = 60
MAX_SECONDS = 12
MONEY_METHOD = "MINUTE_SIGN_SEPARATED_PSE_TARIFF_ESTIMATE"
RECOVERED_METHOD = "MINUTE_SIGN_SEPARATED_PSE_TARIFF_RECORDER_ESTIMATE"
RECORDER_TABLE = "ems_gpt_core_recorder_minute_shadow"
RECORDER_SOURCE = "RECORDER_STATE_AT_MINUTE"
RECORDER_MAP = dict(soc="soc_pct", pv="pv_power_w", load="load_power_w", grid="grid_power_w",
                    hp_heat_consumption="hp_heat_consumption_w", dhw_power="dhw_power_w",
                    hp_cool_consumption="hp_cool_consumption_w")
BATTERY_MODES = ("charge_positive", "discharge_positive")


def sample_number(k, value):
    return number(value, -1000000 if k=="grid_power_w" else -1000 if k.startswith("rce_") else 0,
                  100 if k=="soc_pct" else 1000 if k.startswith("rce_") else 1000000)


def recorder_sample(row, minute, *, legacy_battery_mode="unknown"):
    """Validate the independent immutable Recorder evidence against its UTC key."""
    need(read_utc(date(row["minute_start_utc"]))==minute and row["source"]==RECORDER_SOURCE,
         "RECORDER_IDENTITY")
    observed=minute+timedelta(seconds=3)
    recovered=read_utc(date(row["recovered_at_utc"]))
    need(recovered>=observed,"RECORDER_TIME")
    raw=row["evidence_json"]
    need(type(raw) is str and len(raw.encode())<=16384,"RECORDER_EVIDENCE")
    try:
        e=_strict_json(raw.encode())
        need(e["source"]==RECORDER_SOURCE and e["estimate"] is True
             and e["observation_utc"]==observed.isoformat()
             and set(e["channels"])==set(RECORDER_MAP)|{"battery_direct"},"RECORDER_EVIDENCE")
        values={}
        for k,item in e["channels"].items():
            stamp=datetime.fromisoformat(item["state_at_utc"])
            need(stamp.tzinfo is not None and stamp<=observed,"RECORDER_TIME")
            need(type(item["value"]) in (int,float),"RECORDER_EVIDENCE")
            values[k]=number(item["value"],-1000000 if k in ("grid","battery_direct") else 0,
                             100 if k=="soc" else 1000000)
        mode=e.get("battery_power_mode",legacy_battery_mode)
        direct=values["battery_direct"]
        need(mode in BATTERY_MODES or (direct==0 and mode=="unknown"),"RECORDER_BATTERY_MODE")
        if direct==0: charge=discharge=0.0
        elif mode=="charge_positive": charge,discharge=max(0,direct),max(0,-direct)
        else: charge,discharge=max(0,-direct),max(0,direct)
        result={v:values[k] for k,v in RECORDER_MAP.items()}
        result.update(battery_charge_power_w=charge,battery_discharge_power_w=discharge)
        provenance=dict(source=RECORDER_SOURCE, recovered_at_utc=recovered.isoformat(),
                        battery_power_mode=mode, battery_mode_basis="ARCHIVED" if "battery_power_mode" in e else "LEGACY_CONFIG",
                        evidence=e)
        return result,provenance
    except Missing:
        raise
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):
        raise Missing("RECORDER_EVIDENCE") from None


class Missing(ValueError):
    """Reason is a constant code, never source contents."""


def need(test, reason):
    if not test:
        raise Missing(reason)


def number(value, lower=0, upper=10000):
    need(type(value) in (int, float, str), "MISSING_NUMERIC")
    try:
        v = float(value)
    except (ValueError, OverflowError):
        raise Missing("INVALID_NUMERIC") from None
    need(math.isfinite(v) and lower <= v <= upper, "INVALID_NUMERIC")
    return v


def date(value):
    need(isinstance(value, datetime) and value.tzinfo is None, "INVALID_SQL_DATETIME")
    return value


def same(a,b,tol=1e-6):
    return abs(a-b)<=tol


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(obj):
    return sha256(canonical(obj).encode()).hexdigest()


def verified_trace(raw, attempt, run):
    need(raw is not None, "TRACE_NOT_ARCHIVED")
    try:p=_strict_json(raw)
    except (ValueError, UnicodeError, RecursionError):raise Missing("INCOMPLETE_TRACE") from None
    need(_inspect_payload(p,attempt,run)["trace_quality"]=="INPUT_EVIDENCE_PRESENT","INCOMPLETE_TRACE")
    need(runtime_status(p)=="DECLARED_FINGERPRINT", "UNSUPPORTED_CORE")
    version = p["runtime_provenance"]["app_version"]
    if not settlement_supported(version):
        exc = Missing("UNSUPPORTED_CORE")
        exc.detail = version if isinstance(version, str) and len(version) <= 24 and all(
            part.isdecimal() for part in version.split(".")) else "UNKNOWN"
        raise exc
    corrected=_stage(p["stages"],"HP_ENERGY_INPUT")["rows"]
    stamps=_grid(corrected)
    link,index=linked_entry(p,len(stamps))
    need(link=="LINKED" and verify_rows(p,index,stamps)[0]=="MATCH","UNVERIFIED_PUBLICATION")
    entry=p["stages"][index]
    need(audit_call(entry,corrected,stamps)[0]=="CHECKS_PASSED","UNVERIFIED_FLOW")
    inputs=entry["optimizer_inputs"]["rows"]
    need(_grid(inputs)==stamps,"OPTIMIZER_GRID_MISMATCH")
    return dict(attempt_id=attempt,run_id=run,core_version=p["runtime_provenance"]["app_version"],
        optimizer_sha256=p["publication_evidence"]["optimizer_sha256"],
        archive_sha256=sha256(raw).hexdigest(),
        slots={s:(r,f,m) for s,r,f,m in zip(stamps,inputs,entry["optimizer_result"]["flows"],
                                        p["published_flow_rows"]["rows"])})


def reconcile(header, samples, processes, trace, *, recorder=None, legacy_battery_mode="unknown"):
    """Gate one closed UTC quarter; 15 unique complete minutes, with explicit Recorder provenance."""
    s=read_utc(date(header["slot_start_utc"]))
    local=date(header["slot_start_local"])
    end=date(header["slot_end"])
    recorded=date(header["actual_recorded_at"])
    slot_id=s.strftime("%Y%m%dT%H%MZ")
    need(s.minute%15==0 and s.second==s.microsecond==0 and header["slot_id"]==slot_id
         and end-local==Q and recorded>=end,"INVALID_SLOT")
    run=header["plan_run_id"]
    need(_id(run) and run==trace["run_id"] and s in trace["slots"],"PLAN_RUN_MISMATCH")
    need(header["plan_stage"]=="PUBLISHED" and header["plan_validation_status"]=="ACCEPTED",
         "PLAN_NOT_FINAL")
    # A plan or PPD replaced during the quarter cannot stand for its whole execution.
    published=date(header["plan_published_at"])
    locked=date(header["ppd_locked_at"])
    need(published<=locked<=local,"MID_SLOT_PLAN_OR_PPD")
    need(header["price_source"]=="PSE_API","UNVERIFIED_TARIFF")
    buy,sell=(number(header[k],-1000,1000) for k in ("price_buy_pln_kwh","price_sell_pln_kwh"))
    original,flow,committed=trace["slots"][s]
    need(same(buy,number(original["price_buy_pln_kwh"],-1000,1000)) and
         same(sell,number(original["price_sell_pln_kwh"],-1000,1000)),"PLAN_PRICE_CHANGED")
    for field in FIELDS:
        need(same(number(header[field]),number(committed[field]),1e-9),"COMMITTED_FLOW_CHANGED")
    changed = tuple(field for field in
                    ("forecast_pv_total_kwh","forecast_load_kwh","forecast_heat_pump_load_kwh")
                    if not same(number(header[field]),number(original[field]),2e-6))
    if changed:
        exc = Missing("FORECAST_CHANGED")
        exc.field = changed[0]  # legacy diagnostic
        exc.detail = changed
        exc.forecast_audit = {f: dict(header_kwh=number(header[f]), plan_kwh=number(original[f]),
            delta_kwh=number(header[f])-number(original[f])) for f in changed}
        raise exc
    # PPD may redirect the optimizer's flexible PV to CWU/EV instead of export.
    # Check conservation against the exact selected solver remainder.
    pv_export,cwu,ev,curtail=(number(header[k]) for k in ("planned_pv_export_kwh",
        "planned_pv_to_cwu_kwh","planned_pv_to_ev_kwh","planned_pv_curtail_kwh"))
    remainder=number(flow["pv_export_kwh"])+number(flow["pv_curtail_kwh"])
    need(same(pv_export+cwu+ev+curtail,remainder,1e-5) and
         (sell>0 or pv_export<=1e-6),"PPD_PV_BALANCE_MISMATCH")
    plan_import=number(flow["grid_charge_kwh"])+number(flow["grid_load_kwh"])
    plan_export=number(flow["battery_sell_kwh"])+pv_export

    need(len(processes)==len(PROCESSES) and {r["process_name"] for r in processes}==PROCESSES,
         "PPD_MISSING_OR_DUPLICATE")
    ppd_ids={r["ppd_run_id"] for r in processes}
    need(len(ppd_ids)==1 and _id(next(iter(ppd_ids))),"PPD_RUN_MISMATCH")
    ppd_run=next(iter(ppd_ids))
    evidence_ppd={}
    for p in processes:
        need(p["slot_id"]==slot_id and date(p["slot_start_utc"])==sql(s)
             and p["plan_run_id"]==run and p["module_plan_run_id"]==run
             and p["module_status"]=="COMPLETED","PPD_RUN_MISMATCH")
        need(locked<=date(p["published_at"])<=date(p["module_completed_at"])<=local
             and date(p["valid_until"])>=end,"MID_SLOT_PLAN_OR_PPD")
        need(end<=date(p["recorded_at"])<=recorded+timedelta(minutes=1),"PPD_OBSERVATION_TIME")
        need(type(p["eligible"]) in (int,bool) and p["eligible"] in (0,1)
             and p["planned_state"]==("ON" if p["eligible"] else "OFF")
             and p["effective_state"] in ("ON","OFF"),"PPD_STATE_MISMATCH")
        need(p["control_origin"] in ("AUTO","MANUAL_FORCE_ON","MANUAL_BLOCK","EXTERNAL_MANUAL"),
             "PPD_ORIGIN_UNKNOWN")
        expected_effective={"MANUAL_FORCE_ON":"ON","MANUAL_BLOCK":"OFF",
                            "EXTERNAL_MANUAL":"ON","AUTO":p["planned_state"]}[p["control_origin"]]
        need(p["effective_state"]==expected_effective,"PPD_STATE_MISMATCH")
        need(p["observed_state"] in ("RUNNING","IDLE_OR_DISCONNECTED",None),"PPD_OBSERVATION_UNKNOWN")
        if p["control_origin"]=="EXTERNAL_MANUAL":
            need(p["planned_state"]=="OFF" and p["observed_state"]=="RUNNING","PPD_STATE_MISMATCH")
        measured=None if p["observed_energy_kwh"] is None else number(p["observed_energy_kwh"])
        evidence_ppd[p["process_name"]]=dict(planned=p["planned_state"],effective=p["effective_state"],
            observed=p["observed_state"],observed_energy_kwh=measured,origin=p["control_origin"],
            published_at_local=p["published_at"].isoformat(),recorded_at_local=p["recorded_at"].isoformat())

    if len(samples)>15 or (recorder is None and len(samples)!=15):
        exc=Missing("MINUTE_COVERAGE")
        exc.detail=str(len(samples)) if len(samples)<15 else "16+"
        raise exc
    minute_rows={}
    sources={}
    partial={}
    for r in samples:
        need(r["slot_id"]==slot_id and date(r["slot_start_utc"])==sql(s),"MINUTE_SLOT_MISMATCH")
        elapsed=(date(r["captured_at"])-local).total_seconds()
        need(0<=elapsed<900,"MINUTE_SLOT_MISMATCH")
        i=int(elapsed//60)
        need(i not in minute_rows and i not in partial,"DUPLICATE_MINUTE")
        # Never recover a conflicting/invalid numeric value or an unknown tariff.
        # An existing sample must have both original prices matching the verified slot.
        vals={k:sample_number(k,r[k]) for k in NUMERIC if r[k] is not None or k not in RESEARCH_NUMERIC}
        need(same(vals["rce_buy_pln_kwh"],buy) and same(vals["rce_sell_pln_kwh"],sell),
             "SAMPLED_PRICE_CHANGED")
        if len(vals)!=len(NUMERIC):
            need(recorder is not None,"MISSING_NUMERIC")
            partial[i]=dict(vals,second_in_slot=elapsed)
        else:
            minute_rows[i]=dict(vals,second_in_slot=elapsed)
    if recorder is not None:
        need(len(recorder)<=15,"RECORDER_ROWS_BOUND")
        by_minute={}
        for r in recorder:
            m=read_utc(date(r["minute_start_utc"]))
            need(s<=m<s+Q and m.second==m.microsecond==0 and m not in by_minute,"RECORDER_IDENTITY")
            by_minute[m]=r
        for i in range(15):
            if i in minute_rows: continue
            m=s+timedelta(minutes=i)
            need(m in by_minute,"MINUTE_COVERAGE")
            values,provenance=recorder_sample(by_minute[m],m,legacy_battery_mode=legacy_battery_mode)
            values.update(rce_buy_pln_kwh=buy,rce_sell_pln_kwh=sell,second_in_slot=i*60+3)
            minute_rows[i]=values
            sources[str(i)]=dict(provenance,original_partial=partial.get(i),
                                 tariff_basis="LIVE_SAMPLE" if i in partial else "VERIFIED_PSE_SLOT")
    need(set(minute_rows)==set(range(15)),"MINUTE_COVERAGE")
    ordered=[minute_rows[i] for i in range(15)]
    energy=lambda field: sum(r[field] for r in ordered)/60000
    imported=sum(max(0,r["grid_power_w"]) for r in ordered)/60000
    exported=sum(max(0,-r["grid_power_w"]) for r in ordered)/60000
    purchase=imported*buy
    revenue=exported*sell
    actual_cost=purchase-revenue
    planned_cost=plan_import*buy-plan_export*sell
    actual=dict(import_kwh=imported,export_kwh=exported,pv_kwh=energy("pv_power_w"),
        load_kwh=energy("load_power_w"),hp_electric_kwh=sum(energy(k) for k in
            ("hp_heat_consumption_w","dhw_power_w","hp_cool_consumption_w")),
        battery_charge_kwh=energy("battery_charge_power_w"),battery_discharge_kwh=energy("battery_discharge_power_w"),
        first_soc_pct=ordered[0]["soc_pct"],last_soc_pct=ordered[-1]["soc_pct"],
        purchase_pln=purchase,export_revenue_pln=revenue,net_pln=actual_cost)
    plan=dict(import_kwh=plan_import,export_kwh=plan_export,first_soc_pct=number(committed["soc_start_plan_pct"]),
              last_soc_pct=number(committed["soc_end_plan_pct"]),net_pln=planned_cost,
              pv_kwh=number(original["forecast_pv_total_kwh"]),
              native_load_kwh=number(original["forecast_load_kwh"]),
              hp_forecast_kwh=number(original["forecast_heat_pump_load_kwh"]),
              pv_to_cwu_kwh=cwu,pv_to_ev_kwh=ev,pv_curtail_kwh=curtail)
    result=dict(contract=CONTRACT,method=RECOVERED_METHOD if sources else MONEY_METHOD,slot_start_utc=s.isoformat(),slot_id=slot_id,
        plan_run_id=run,ppd_run_id=ppd_run,attempt_id=trace["attempt_id"],core_version=trace["core_version"],
        trace_sha256=trace["archive_sha256"],optimizer_sha256=trace["optimizer_sha256"],
        plan_published_at_local=published.isoformat(),ppd_locked_at_local=locked.isoformat(),
        actual_recorded_at_local=recorded.isoformat(),buy_pln_kwh=buy,sell_pln_kwh=sell,
        actual=actual,plan=plan,net_delta_pln=actual_cost-planned_cost,
        ppd=evidence_ppd,minute_samples=ordered,invoice="NOT_VALIDATED",savings="NOT_VALIDATED",
        soc_basis="FIRST_LAST_MINUTE_SAMPLES",actuation=False)
    if sources:
        result.update(quality="RECOVERED",live_minutes=15-len(sources),recovered_minutes=len(sources),
                      recorder_provenance=sources,eligible_for_live_settlement=False)
    return result


def economic_quality(e):
    """Legacy LIVE hashes stay byte-identical; recovered evidence is explicit."""
    if e["method"]==MONEY_METHOD:
        need("recorder_provenance" not in e and e.get("quality","LIVE")=="LIVE","ARCHIVE_EVIDENCE")
        return "LIVE",0
    need(e["method"]==RECOVERED_METHOD and e["quality"]=="RECOVERED"
         and e["eligible_for_live_settlement"] is False,"ARCHIVE_EVIDENCE")
    sources=e["recorder_provenance"]
    n=e["recovered_minutes"]
    need(type(n) is int and 1<=n<=15 and e["live_minutes"]==15-n
         and type(sources) is dict and len(sources)==n and set(sources)<={str(i) for i in range(15)},
         "ARCHIVE_EVIDENCE")
    start=datetime.fromisoformat(e["slot_start_utc"])
    for key,p in sources.items():
        i=int(key);minute=start+timedelta(minutes=i)
        recovered=datetime.fromisoformat(p["recovered_at_utc"])
        need(recovered.tzinfo is not None and recovered.utcoffset()==timedelta(0),"ARCHIVE_EVIDENCE")
        mode=p["battery_power_mode"]
        values,provenance=recorder_sample(dict(minute_start_utc=sql(minute),
            recovered_at_utc=sql(recovered),source=p["source"],evidence_json=canonical(p["evidence"])),
            minute,legacy_battery_mode=mode)
        need(provenance["battery_mode_basis"]==p["battery_mode_basis"] and
             provenance["battery_power_mode"]==mode,"ARCHIVE_EVIDENCE")
        sample=e["minute_samples"][i]
        need(sample["second_in_slot"]==i*60+3 and all(same(sample[k],v) for k,v in values.items()),
             "ARCHIVE_EVIDENCE")
        partial=p["original_partial"]
        if partial is None:
            need(p["tariff_basis"]=="VERIFIED_PSE_SLOT","ARCHIVE_PRICE")
        else:
            need(p["tariff_basis"]=="LIVE_SAMPLE" and type(partial) is dict
                 and same(sample_number("rce_buy_pln_kwh",partial["rce_buy_pln_kwh"]),e["buy_pln_kwh"])
                 and same(sample_number("rce_sell_pln_kwh",partial["rce_sell_pln_kwh"]),e["sell_pln_kwh"]),
                 "ARCHIVE_PRICE")
    return "RECOVERED",n


def recovered_economics(e,archived_at=None):
    """Only the reconstructed minutes, not their whole quarters; signed PSE costs.

    Call after economic_quality/integrity validation. Latency is measured from
    the last required recovered minute to the actual durable archive write.
    """
    sources=e.get("recorder_provenance",{})
    rows=[e["minute_samples"][int(i)] for i in sources]
    imp=math.fsum(max(0,r["grid_power_w"]) for r in rows)/60000
    exp=math.fsum(max(0,-r["grid_power_w"]) for r in rows)/60000
    purchase=imp*e["buy_pln_kwh"];revenue=exp*e["sell_pln_kwh"]
    latency=None
    if sources and archived_at is not None:
        ready=max(datetime.fromisoformat(v["recovered_at_utc"]) for v in sources.values())
        delay=(read_utc(archived_at)-ready).total_seconds()
        if delay>=0:latency=delay
    return dict(recovered_import_kwh=imp,recovered_export_kwh=exp,recovered_purchase_pln=purchase,
                recovered_export_revenue_pln=revenue,recovered_net_pln=purchase-revenue,
                recovered_latency_seconds=latency)

RECOVERED_SUM_FIELDS=("recovered_import_kwh","recovered_export_kwh","recovered_purchase_pln",
                      "recovered_export_revenue_pln","recovered_net_pln")

def recovered_totals(rows):
    delays=[r["recovered_latency_seconds"] for r in rows if r.get("recovered_latency_seconds") is not None]
    return dict({k:math.fsum(r.get(k,0) for r in rows) for k in RECOVERED_SUM_FIELDS},
                recovered_latency_samples=len(delays),recovered_latency_mean_seconds=math.fsum(delays)/len(delays) if delays else None,
                recovered_latency_max_seconds=max(delays) if delays else None)


def minute_source_counts(rows,start,end,zone,*,include_quality=False):
    """Count unique original minutes on the UTC grid, not simply SQL rows."""
    counts=Counter()
    invalid=0
    incomplete=set()
    for r in rows:
        try:
            q=read_utc(r["slot_start_utc"])
            local=q.astimezone(zone).replace(tzinfo=None)
            elapsed=(date(r["captured_at"])-local).total_seconds()
            if not start<=q<end or not 0<=elapsed<900 or q.minute%15 or q.second or q.microsecond:
                raise ValueError("outside slot")
            m=q+timedelta(minutes=int(elapsed//60))
            counts[m]+=1
            if include_quality and r["incomplete"]:
                incomplete.add(m)
        except (Missing,ValueError,TypeError,KeyError,AttributeError):
            invalid+=1
    if include_quality:
        return counts,invalid,{m for m in incomplete if counts[m]==1}
    return counts,invalid


def minute_source_coverage(rows,start,end,zone):
    counts,invalid=minute_source_counts(rows,start,end,zone)
    expected=int((end-start).total_seconds()//60)
    missing=[start+timedelta(minutes=i) for i in range(expected) if start+timedelta(minutes=i) not in counts]
    return dict(window_start_utc=start,window_end_utc=end,expected_minutes=expected,
                written_minutes=len(counts),missing_minutes=len(missing),
                duplicate_minutes=sum(n>1 for n in counts.values()),invalid_rows=invalid,
                latest_minute_utc=max(counts,default=None),
                missing_minute_utc=missing)


def research_minute_coverage(counts,shadow,start,end,*,incomplete=()):
    """Coverage only, not a financial result or a settlement acceptance gate."""
    expected=int((end-start)/timedelta(minutes=1))
    need(0<=expected<=10080 and start.minute%15==end.minute%15==0
         and start.second==end.second==start.microsecond==end.microsecond==0 and expected%15==0,
         "INVALID_WINDOW")
    originals=estimates=duplicates=full_original=full_shadow=partial=partial_recovered=0
    incomplete=set(incomplete)
    for i in range(0,expected,15):
        good=filled=0
        for j in range(15):
            m=start+timedelta(minutes=i+j)
            count=counts.get(m,0)
            if count>1:duplicates+=1
            elif count==1 and m not in incomplete:originals+=1;good+=1
            else:
                if count==1:partial+=1
                if m in shadow:
                    estimates+=1;filled+=1
                    if count==1:partial_recovered+=1
        if good==15:full_original+=1
        elif good+filled==15:full_shadow+=1
    return dict(window_start_utc=start,window_end_utc=end,expected_minutes=expected,
                original_unique_minutes=originals,recovered_minutes=estimates,
                duplicate_minutes=duplicates,incomplete_live_minutes=partial,
                recovered_incomplete_live_minutes=partial_recovered,
                unresolved_minutes=expected-originals-estimates,
                expected_quarters=expected//15,original_complete_quarters=full_original,
                shadow_completed_quarters=full_shadow,
                research_complete_quarters=full_original+full_shadow,
                unresolved_quarters=expected//15-full_original-full_shadow,
                eligible_for_live_settlement=False)


class SettlementStore(Store):
    def candidates(self,start,end,after,*,exclude=()):
        need(len(exclude)<=672,"INVALID_WINDOW")
        clause=" AND s.slot_start_utc NOT IN ("+",".join(["%s"]*len(exclude))+")" if exclude else ""
        with self.connection() as conn,conn.cursor() as c:
            c.execute(f"""SELECT s.* FROM {SLOTS} s LEFT JOIN {ARCHIVE} a
                ON a.slot_start_utc=s.slot_start_utc WHERE s.slot_start_utc>=%s AND s.slot_start_utc<%s
                AND s.slot_start_utc<%s AND a.slot_start_utc IS NULL{clause}
                ORDER BY s.slot_start_utc DESC LIMIT %s""",(sql(start),sql(end),sql(after),*(sql(t) for t in exclude),PAGE))
            return list(c.fetchall())

    def recovery_index(self,start,end):
        """Rebuild the bounded queue from immutable Core timestamps on every tick.

        Only existing read grants, never read the large JSON until qualification.
        A count + latest timestamp identifies new append-only evidence in a quarter.
        """
        with self.connection() as conn,conn.cursor() as c:
            c.execute(f"""SELECT s.slot_start_utc,COUNT(*) AS n,MAX(r.recovered_at_utc) AS last_recovered
                FROM {SLOTS} s JOIN {RECORDER_TABLE} r
                  ON r.minute_start_utc>=s.slot_start_utc AND r.minute_start_utc<s.slot_start_utc+INTERVAL 15 MINUTE
                LEFT JOIN {ARCHIVE} a ON a.slot_start_utc=s.slot_start_utc
                WHERE s.slot_start_utc>=%s AND s.slot_start_utc<%s AND a.slot_start_utc IS NULL
                  AND r.minute_start_utc>=%s AND r.minute_start_utc<%s AND r.source=%s
                GROUP BY s.slot_start_utc ORDER BY s.slot_start_utc DESC LIMIT 673""",
                (sql(start),sql(end),sql(start),sql(end),RECORDER_SOURCE))
            rows=list(c.fetchall())
        need(len(rows)<=672,"RECOVERY_INDEX_BOUND")
        result={}
        for r in rows:
            m=read_utc(r["slot_start_utc"]);n=r["n"]
            need(start<=m<end and m.minute%15==m.second==m.microsecond==0 and m not in result
                 and type(n) is int and 1<=n<=15,"RECOVERY_INDEX_IDENTITY")
            result[m]=(n,read_utc(r["last_recovered"]))
        return result

    def headers_for(self,stamps):
        if not stamps:return []
        need(len(stamps)<=RECOVERY_PAGE+AUDIT_PAGE,"RECOVERY_PAGE_BOUND")
        placeholders=",".join(["%s"]*len(stamps))
        with self.connection() as conn,conn.cursor() as c:
            c.execute(f"""SELECT s.* FROM {SLOTS} s LEFT JOIN {ARCHIVE} a ON a.slot_start_utc=s.slot_start_utc
                WHERE s.slot_start_utc IN ({placeholders}) AND a.slot_start_utc IS NULL
                ORDER BY s.slot_start_utc DESC LIMIT %s""",(*(sql(t) for t in stamps),len(stamps)+1))
            rows=list(c.fetchall())
        identities=[read_utc(r["slot_start_utc"]) for r in rows]
        need(len(identities)==len(set(identities)) and set(identities)<=set(stamps),"RECOVERY_HEADER_IDENTITY")
        return rows

    def minute_coverage(self,start,end,zone):
        # Last closed day through the established read-only view. No grants required.
        with self.connection() as conn,conn.cursor() as c:
            c.execute(f"""SELECT slot_start_utc,captured_at FROM {SAMPLES}
                WHERE slot_start_utc>=%s AND slot_start_utc<%s
                ORDER BY slot_start_utc,captured_at LIMIT 3001""",(sql(start),sql(end)))
            rows=list(c.fetchall())
        if len(rows)>3000:raise ValueError("minute rows exceed bound")
        return minute_source_coverage(rows,start,end,zone)

    def research_coverage(self,end,zone):
        # Only timestamp/source access to the Core shadow archive; never read values.
        start=end-timedelta(days=7)
        counts=Counter()
        incomplete=set()
        invalid=0
        with self.connection() as conn,conn.cursor() as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            for day in range(7):
                left=start+timedelta(days=day);right=left+timedelta(days=1)
                c.execute(f"""SELECT slot_start_utc,captured_at,{RESEARCH_INCOMPLETE_SQL} FROM {SAMPLES}
                    WHERE slot_start_utc>=%s AND slot_start_utc<%s
                    ORDER BY slot_start_utc,captured_at LIMIT 3001""",(sql(left),sql(right)))
                rows=list(c.fetchall())
                need(len(rows)<=3000,"MINUTE_ROWS_BOUND")
                day_counts,bad,partial=minute_source_counts(rows,left,right,zone,include_quality=True)
                counts.update(day_counts);invalid+=bad;incomplete.update(partial)
            c.execute("""SELECT minute_start_utc,source FROM ems_gpt_core_recorder_minute_shadow
                WHERE minute_start_utc>=%s AND minute_start_utc<%s
                ORDER BY minute_start_utc LIMIT 10081""",(sql(start),sql(end)))
            rows=list(c.fetchall())
            need(len(rows)<=10080,"SHADOW_ROWS_BOUND")
        shadow=set()
        for row in rows:
            m=read_utc(row["minute_start_utc"])
            if row["source"]=="RECORDER_STATE_AT_MINUTE" and start<=m<end and m.second==m.microsecond==0:
                shadow.add(m)
        return dict(coverage_24h=research_minute_coverage(counts,shadow,end-timedelta(days=1),end,incomplete=incomplete),
                    coverage_7d=research_minute_coverage(counts,shadow,start,end,incomplete=incomplete),invalid_rows=invalid)

    def coverage_stamps(self,start,end):
        """One bounded read of available source headers and archived identities."""
        with self.connection() as conn,conn.cursor() as c:
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            result=[]
            for table in (SLOTS,ARCHIVE):
                c.execute(f"""SELECT DISTINCT slot_start_utc FROM {table}
                    WHERE slot_start_utc>=%s AND slot_start_utc<%s
                    ORDER BY slot_start_utc LIMIT 673""",(sql(start),sql(end)))
                result.append({read_utc(r["slot_start_utc"]) for r in c.fetchall()})
        return tuple(result)

    def read_slot(self,header):
        with self.connection() as conn,conn.cursor() as c:
            # Consistent snapshot: re-read header, samples, PPD together.
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            c.execute(f"SELECT * FROM {SLOTS} WHERE slot_start_local=%s AND slot_id=%s LIMIT 2",
                      (header["slot_start_local"],header["slot_id"]))
            rows=list(c.fetchall())
            need(len(rows)==1 and rows[0]==header,"SOURCE_CHANGED")
            c.execute(f"SELECT * FROM {SAMPLES} WHERE slot_id=%s AND slot_start_utc=%s ORDER BY captured_at LIMIT 16",
                      (header["slot_id"],header["slot_start_utc"]))
            samples=list(c.fetchall())
            c.execute(f"SELECT * FROM {PPD} WHERE slot_id=%s AND slot_start_utc=%s LIMIT 7",
                      (header["slot_id"],header["slot_start_utc"]))
            processes=list(c.fetchall())
        return samples,processes

    def read_recorder_slot(self,header):
        start=read_utc(header["slot_start_utc"])
        with self.connection() as conn,conn.cursor() as c:
            c.execute(f"""SELECT minute_start_utc,recovered_at_utc,source,
                CASE WHEN OCTET_LENGTH(evidence_json)<=16384 THEN evidence_json ELSE NULL END AS evidence_json
                FROM {RECORDER_TABLE} WHERE minute_start_utc>=%s AND minute_start_utc<%s
                ORDER BY minute_start_utc LIMIT 16""",(sql(start),sql(start+Q)))
            return list(c.fetchall())

    def trace_for(self,run):
        need(_id(run),"PLAN_RUN_MISMATCH")
        with self.connection() as conn,conn.cursor() as c:
            c.execute(f"SELECT attempt_id FROM {TABLE} WHERE run_id=%s ORDER BY attempt_id LIMIT 2",(run,))
            rows=list(c.fetchall())
        need(len(rows)==1,"TRACE_NOT_UNIQUE_OR_PENDING")
        attempt=rows[0]["attempt_id"]
        raw=ReplayArchive(self.config).read_verified(attempt)
        need(raw is not None,"TRACE_NOT_ARCHIVED")
        # Always verify the durable archive bytes, including SHA-256, before
        # reusing only compact validated evidence. No unverified data is cached.
        key=(run,attempt,sha256(raw).hexdigest())
        if getattr(self,"_trace_cache_key",None)==key:
            return self._trace_cache
        trace=verified_trace(raw,attempt,run)
        forecast_fields=("price_buy_pln_kwh","price_sell_pln_kwh","forecast_pv_total_kwh",
                         "forecast_load_kwh","forecast_heat_pump_load_kwh")
        flow_fields=("pv_export_kwh","pv_curtail_kwh","grid_charge_kwh","grid_load_kwh","battery_sell_kwh")
        trace["slots"]={t:({k:r[k] for k in forecast_fields},{k:f[k] for k in flow_fields},
                           {k:m[k] for k in FIELDS}) for t,(r,f,m) in trace["slots"].items()}
        self._trace_cache_key,self._trace_cache=key,trace
        return trace

    def archive(self,evidence,at):
        encoded=canonical(evidence)
        stamp=sql(datetime.fromisoformat(evidence["slot_start_utc"]))
        with self.connection() as conn,conn.cursor() as c:
            c.execute(f"SELECT evidence_sha256 FROM {ARCHIVE} WHERE slot_start_utc=%s",(stamp,))
            row=c.fetchone()
            h=digest(evidence)
            if row:
                need(row["evidence_sha256"]==h,"IMMUTABLE_CONFLICT")
                return False
            c.execute(f"""INSERT INTO {ARCHIVE}(slot_start_utc,slot_id,plan_run_id,ppd_run_id,
                attempt_id,archived_at_utc,evidence_sha256,evidence_json) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
                (stamp,evidence["slot_id"],evidence["plan_run_id"],evidence["ppd_run_id"],
                 evidence["attempt_id"],sql(at),h,encoded))
        return True

    def summary(self,start,end):
        with self.connection() as conn,conn.cursor() as c:
            c.execute(f"""SELECT slot_start_utc,evidence_sha256,evidence_json,archived_at_utc FROM {ARCHIVE}
                WHERE slot_start_utc>=%s AND slot_start_utc<%s ORDER BY slot_start_utc LIMIT 97""",
                (sql(start),sql(end)))
            rows=list(c.fetchall())
        evidence=[]
        for r in rows:
            e=_strict_json(r["evidence_json"].encode())
            need(e["contract"]==CONTRACT and digest(e)==r["evidence_sha256"]
                 and datetime.fromisoformat(e["slot_start_utc"])==read_utc(r["slot_start_utc"]),"ARCHIVE_INTEGRITY")
            evidence.append(e)
        result=summarize(evidence,start,end,archived_times=[r.get("archived_at_utc") for r in rows])
        if rows and rows[-1].get("archived_at_utc") is not None:
            result["latest"]["archived_at_utc"]=read_utc(rows[-1]["archived_at_utc"])
        return result


def summarize(rows,start,end,*,archived_times=None):
    expected=int((end-start)/Q)
    need(0<=expected<=96 and len(rows)<=expected,"INVALID_WINDOW")
    stamps=[datetime.fromisoformat(e["slot_start_utc"]) for e in rows]
    need(stamps==sorted(set(stamps)) and all(start<=s<end for s in stamps),"INVALID_WINDOW")
    complete=stamps==[start+i*Q for i in range(expected)] and expected>0
    qualities=[economic_quality(e) for e in rows]
    metrics=dict(window_start_utc=start,window_end_utc=end,expected_slots=expected,
                 accepted_slots=len(rows),missing_slots=expected-len(rows),complete_window=complete,
                 live_slots=sum(q=="LIVE" for q,n in qualities),
                 recovered_slots=sum(q=="RECOVERED" for q,n in qualities),
                 recovered_minutes=sum(n for q,n in qualities))
    times=archived_times if archived_times is not None else [None]*len(rows)
    need(len(times)==len(rows),"ARCHIVE_IDENTITY")
    metrics.update(recovered_totals([recovered_economics(e,t) for e,t in zip(rows,times)]))
    if not rows:return metrics
    metrics.update(observed_import_kwh=sum(e["actual"]["import_kwh"] for e in rows),
        observed_export_kwh=sum(e["actual"]["export_kwh"] for e in rows),
        observed_net_pln=sum(e["actual"]["net_pln"] for e in rows),
        planned_net_pln=sum(e["plan"]["net_pln"] for e in rows),
        observed_hp_kwh=sum(e["actual"]["hp_electric_kwh"] for e in rows),
        net_delta_pln=sum(e["net_delta_pln"] for e in rows),
        override_observations=sum(p["origin"]!="AUTO" for e in rows for p in e["ppd"].values()),
        unknown_observations=sum(p["observed"] is None for e in rows for p in e["ppd"].values()),
        off_running_observations=sum(p["effective"]=="OFF" and p["observed"]=="RUNNING"
                                      for e in rows for p in e["ppd"].values()),
        latest=dict(slot_start_utc=rows[-1]["slot_start_utc"],actual=rows[-1]["actual"],
                    plan=rows[-1]["plan"],ppd=rows[-1]["ppd"],net_delta_pln=rows[-1]["net_delta_pln"],
                    quality=qualities[-1][0]))
    # Even a complete day is not an equal-SOC counterfactual. Only present
    # endpoint samples when all quarters are available and consecutive.
    if complete:
        metrics.update(first_soc_pct=rows[0]["actual"]["first_soc_pct"],
                       last_soc_pct=rows[-1]["actual"]["last_soc_pct"])
    return metrics


def classify_coverage(start,end,headers,archived,rejections):
    """Partition the UTC grid, not the number of repeated failed attempts."""
    grid={start+i*Q for i in range(int((end-start)/Q))}
    headers, archived = set(headers), set(archived)
    accepted=grid & archived
    unavailable=grid-accepted-headers
    eligible=(grid & headers)-accepted
    rejected=eligible & rejections.keys()
    pending=eligible-rejected
    fields, versions, minute_counts = Counter(), Counter(), Counter()
    for k in rejected:
        reason, detail = rejections[k]
        if reason == "FORECAST_CHANGED" and detail:
            fields.update(detail if isinstance(detail, tuple) else (detail,))
        elif reason == "UNSUPPORTED_CORE":
            versions[detail or "UNKNOWN"] += 1
        elif reason == "MINUTE_COVERAGE":
            minute_counts[detail or "UNKNOWN"] += 1
    permanent={k for k in rejected if rejections[k][0] in PERMANENT_REASONS}
    waiting={k for k in rejected if rejections[k][0] in RECOVERY_REASONS}
    return dict(expected_slots=len(grid),archived_slots=len(accepted),
                permanent_rejected_slots=len(permanent),temporary_rejected_slots=len(rejected-permanent),
                awaiting_recovery_slots=len(waiting),
                source_header_missing_slots=len(unavailable),pending_slots=len(pending),
                rejected_slots=len(rejected),
                rejection_reasons=dict(Counter(rejections[k][0] for k in rejected)),
                forecast_changed_fields=dict(fields), unsupported_core_versions=dict(versions),
                minute_sample_counts=dict(minute_counts))


def classify_daily_coverage(start, end, headers, archived, rejections, zone):
    """Same source snapshot and UTC grid as coverage_168h; local DST-safe days."""
    days = {}
    for i in range(int((end-start)/Q)):
        stamp = start + i*Q
        days.setdefault(stamp.astimezone(zone).date(), []).append(stamp)
    out = []
    for day, stamps in sorted(days.items()):
        left, right = stamps[0], stamps[-1]+Q
        out.append(dict(local_day=day.isoformat(), window_start_utc=left, window_end_utc=right,
                        **classify_coverage(left,right,headers,archived,rejections)))
    return out


class SettlementWorker:
    def __init__(self,enabled,store,status,stop,*,lookback=LOOKBACK,clock=now,monotonic=time.monotonic,
                 zone=timezone.utc,checkpoint=None,legacy_battery_mode="unknown"):
        self.enabled,self.store,self.status,self.stop=enabled,store,status,stop
        self.lookback=lookback
        self.zone=zone
        self.legacy_battery_mode=legacy_battery_mode
        self.clock,self.monotonic=clock,monotonic
        self.next=self.cursor=None
        self.next_research_coverage=None
        self.reasons=Counter()
        self.reason_slots={}
        self.recovery_seen={}  # re-created safely from durable source after a restart
        self.forecast_audits={}
        self.next_full_recheck=None
        self.full_recheck=False
        self.checkpoint=checkpoint
        self.checkpoint_state="DISABLED" if checkpoint is None else "OK"
        if checkpoint is not None and enabled:
            try:self.cursor,self.reason_slots=checkpoint.load()
            except (OSError,ValueError,TypeError,KeyError,OverflowError):
                self.checkpoint_state="UNAVAILABLE"
        self.publish(dict(state="WAITING" if enabled else "DISABLED"))

    def publish(self,report):
        self.status.update(core_settlement=dict(contract=CONTRACT,research_only=True,actuation=False,
            method=MONEY_METHOD,recovered_method=RECOVERED_METHOD,invoice="NOT_VALIDATED",savings="NOT_VALIDATED",**report))

    def tick(self):
        t=utc(self.clock())
        if not self.enabled or self.stop.is_set() or self.next is not None and t<self.next:return
        self.next=t+timedelta(seconds=INTERVAL)
        end=(t-LAG).replace(minute=((t-LAG).minute//15)*15,second=0,microsecond=0)
        start=end-self.lookback
        self.reason_slots={k:v for k,v in self.reason_slots.items() if start<=k<end}
        self.recovery_seen={k:v for k,v in self.recovery_seen.items() if start<=k<end}
        self.forecast_audits={k:v for k,v in self.forecast_audits.items() if start<=k<end}
        if self.next_full_recheck is None:self.next_full_recheck=t+FULL_RECHECK
        if t>=self.next_full_recheck:
            self.full_recheck=True;self.cursor=end;self.next_full_recheck=t+FULL_RECHECK
        if self.cursor is None or not start<=self.cursor<=end:
            self.cursor=end
            self.reasons.clear()
        # Monitor is independent of evidence rejection and does not change validation.
        # Prioritize the established settlement work; run the extra bounded read after it.
        deadline=self.monotonic()+MAX_SECONDS
        try:
            exclude=() if self.full_recheck else tuple(sorted(k for k,(r,_) in self.reason_slots.items() if r in PERMANENT_REASONS))
            candidates=self.store.candidates(start,end,self.cursor,exclude=exclude)
            if not candidates:
                self.cursor=None;self.full_recheck=False
            # Reserve the latest closed quarter independently of the backfill cursor.
            # An old rejected slot cannot delay today's newly closed quarter.
            recent=self.store.candidates(max(start,end-Q),end,end)
            # New Recorder evidence takes priority independently of the chronological cursor.
            # A bad/missing optional read never stalls live settlement or fallback scanning.
            recovery_index={};queue_state="OK";priority=[];selected=[];audit=[]
            recent_ids={read_utc(h["slot_start_utc"]) for h in recent}
            try:
                recovery_index=self.store.recovery_index(start,end)
                if not isinstance(recovery_index,dict):raise ValueError("bad recovery index")
                eligible={k:v for k,v in recovery_index.items()
                          if self.reason_slots.get(k,(None,None))[0] not in PERMANENT_REASONS}
                priority=sorted((k for k,v in eligible.items() if k not in recent_ids and
                    (k not in self.recovery_seen or self.recovery_seen[k][0]!=v or
                     t-self.recovery_seen[k][1]>=RETRY_SAME_EVIDENCE)),
                    key=lambda k:(self.recovery_seen.get(k,(None,datetime.min.replace(tzinfo=timezone.utc)))[0]==eligible[k],
                                  -eligible[k][1].timestamp(),-k.timestamp()))
                selected=priority[:RECOVERY_PAGE]
            except Exception:
                recovery_index={};queue_state="UNAVAILABLE";priority=[];selected=[]
            audit=sorted((k for k,(r,_) in self.reason_slots.items() if r=="FORECAST_CHANGED" and
                          k not in self.forecast_audits and k not in recent_ids),reverse=True)[:AUDIT_PAGE]
            try:
                priority_headers=self.store.headers_for(selected+audit) if selected or audit else []
                if not isinstance(priority_headers,list):raise ValueError("bad recovery headers")
            except Exception:
                queue_state="UNAVAILABLE";priority_headers=[];priority=[];selected=[];audit=[]
            # Reserve the recent quarter; then recovery, periodic backfill and forecast audit.
            by_stamp={read_utc(h["slot_start_utc"]):h for h in priority_headers}
            work=[];scheduled=set()
            for h in recent+[by_stamp[k] for k in selected if k in by_stamp]+candidates+[by_stamp[k] for k in audit if k in by_stamp]:
                stamp=read_utc(h["slot_start_utc"])
                if stamp not in scheduled:work.append(h);scheduled.add(stamp)
            attempted=set()
            trace_run=object();trace=None;failure=None
            for h in work:
                if self.stop.is_set() or self.monotonic()>=deadline:break
                stamp=read_utc(h["slot_start_utc"]);attempted.add(stamp)
                if stamp in recovery_index:self.recovery_seen[stamp]=(recovery_index[stamp],t)
                try:
                    run=h["plan_run_id"]
                    if trace_run != run:
                        trace_run=run;trace=None;failure=None
                        try:
                            trace=self.store.trace_for(run)
                        except Missing as exc:
                            failure=(str(exc),getattr(exc,"detail",getattr(exc,"field",None)))
                    if failure is not None:
                        code,detail=failure
                        self.reasons[code]+=1
                        self.reason_slots[read_utc(h["slot_start_utc"])]=(code,detail)
                        if stamp in audit:self.forecast_audits[stamp]=dict(state="REJECTED",reason=code)
                        continue
                    samples,processes=self.store.read_slot(h)
                    try:
                        evidence=reconcile(h,samples,processes,trace)
                    except Missing as exc:
                        if str(exc) not in ("MISSING_NUMERIC","MINUTE_COVERAGE") or len(samples)>15:
                            raise
                        try:
                            recorder=self.store.read_recorder_slot(h)
                        except Exception as error:
                            # Unavailable optional permission cannot stall live settlements.
                            if getattr(error,"args",())[0:1] in ((1044,),(1142,),(1143,),(1146,)):
                                raise Missing("RECORDER_READ_UNAVAILABLE") from None
                            raise
                        if not recorder: raise
                        evidence=reconcile(h,samples,processes,trace,recorder=recorder,
                                           legacy_battery_mode=self.legacy_battery_mode)
                    self.store.archive(evidence,utc(self.clock()))
                    self.reason_slots.pop(stamp,None)
                    self.forecast_audits.pop(stamp,None)
                except Missing as exc:
                    self.reasons[str(exc)]+=1
                    self.reason_slots[stamp]=(str(exc),getattr(exc,"detail",getattr(exc,"field",None)))
                    if str(exc)=="FORECAST_CHANGED":self.forecast_audits[stamp]=dict(state="REJECTED",reason=str(exc),fields=getattr(exc,"forecast_audit",{}))
                    elif stamp in audit:self.forecast_audits[stamp]=dict(state="REJECTED",reason=str(exc))
                except (KeyError,TypeError,ValueError,OverflowError,RecursionError):
                    self.reasons["INVALID_EVIDENCE"]+=1
                    self.reason_slots[read_utc(h["slot_start_utc"])]=("INVALID_EVIDENCE",None)
                    if stamp in audit:self.forecast_audits[stamp]=dict(state="REJECTED",reason="INVALID_EVIDENCE")
            for h in candidates:
                stamp=read_utc(h["slot_start_utc"])
                if stamp not in attempted:break
                self.cursor=stamp
            summary=self.store.summary(end-timedelta(hours=24),end)
            headers,archived=self.store.coverage_stamps(start,end)
            # A restored SQL database/late successful insert wins over local diagnostics.
            self.reason_slots={k:v for k,v in self.reason_slots.items() if k not in archived}
            coverage=classify_coverage(start,end,headers,archived,self.reason_slots)
            self.forecast_audits={k:v for k,v in self.forecast_audits.items() if k in self.reason_slots and self.reason_slots[k][0]=="FORECAST_CHANGED"}
            forecast_audit={"checked_slots":len(self.forecast_audits),"rejected_slots":coverage["rejection_reasons"].get("FORECAST_CHANGED",0),
                            "max_abs_delta_kwh":{f:max(abs(v["fields"][f]["delta_kwh"]) for v in self.forecast_audits.values() if f in v.get("fields",{}))
                                for f in sorted({f for v in self.forecast_audits.values() for f in v.get("fields",{})})},
                            "examples":[dict(slot_start_utc=k,**v) for k,v in sorted(self.forecast_audits.items(),reverse=True)[:5]]}
            queue=dict(state=queue_state,evidence_slots=(len(recovery_index) if queue_state=="OK" else None),due_slots=(len(set(priority)-attempted-archived) if queue_state=="OK" else None),
                       attempted_slots=len(attempted & set(recovery_index)),waiting_slots=coverage["awaiting_recovery_slots"],
                       retry_same_evidence_seconds=int(RETRY_SAME_EVIDENCE.total_seconds()))
            if self.checkpoint is not None:
                try:
                    self.checkpoint.save(self.cursor,self.reason_slots)
                    self.checkpoint_state="OK"
                except (OSError,ValueError,TypeError,KeyError,OverflowError):
                    self.checkpoint_state="UNAVAILABLE"
            self.publish(dict(state="IDLE" if not work else "SCANNING",
                recovery_queue=queue,forecast_audit=forecast_audit,
                coverage_168h=coverage,
                coverage_days=classify_daily_coverage(start,end,headers,archived,self.reason_slots,self.zone),
                checked_at_utc=t,reasons=dict(self.reasons),checkpoint_state=self.checkpoint_state,
                scan_cursor_utc=self.cursor,
                rejection_window_start_utc=start,rejection_window_end_utc=end,
                rejection_unique_slots=coverage["rejected_slots"],
                rejection_reasons=coverage["rejection_reasons"],
                forecast_changed_fields=coverage["forecast_changed_fields"],
                **summary))
        except Exception as exc:
            code=getattr(exc,"args",())[0] if getattr(exc,"args",()) else None
            self.publish(dict(state="RETRYING",reason="SCHEMA_OR_GRANTS" if code in (1044,1142,1146,1356,1449) else "SQL_OR_INTEGRITY",
                              checked_at_utc=t))

        try:
            v=self.store.minute_coverage(end-timedelta(hours=24),end,self.zone)
            if not isinstance(v,dict):raise ValueError("unexpected coverage")
            self.status.update(core_minute_coverage=dict(v,state="OK",
                checked_at_utc=t,research_only=True,actuation=False))
        except Exception:
            self.status.update(core_minute_coverage=dict(state="UNAVAILABLE",checked_at_utc=t,
                error="CORE_MINUTE_VIEW_UNAVAILABLE",research_only=True,actuation=False))

        # Separate, read-only research monitor; failure cannot affect settlement.
        if self.next_research_coverage is None or t>=self.next_research_coverage:
            self.next_research_coverage=t+timedelta(minutes=5)
            try:
                v=self.store.research_coverage(end,self.zone)
                self.status.update(core_recorder_research_coverage=dict(v,state="OK",
                    checked_at_utc=t,research_only=True,actuation=False))
            except Exception:
                self.status.update(core_recorder_research_coverage=dict(state="UNAVAILABLE",
                    checked_at_utc=t,error="CORE_RECORDER_SHADOW_READ_UNAVAILABLE",
                    research_only=True,actuation=False))

    def loop(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(15 if self.enabled else 60)

