"""Preserve real Core planner traces before their source's 7-day retention.

This is evidence collection, not an optimizer, historical forecast synthesis,
price/consumption replay, or proof of savings. Source table is SELECT-only;
archive is INSERT-only and is optional until the DBA provisions it.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import gzip
from itertools import chain
import json
import math
import re
import time

from .learning_store import Store
from .weather_shadow import now, sql, utc

SOURCE = "ems_gpt_planner_traces"
TABLE = "ems_gpt_hp_core_trace_archive"
CONTRACT = "CORE_TRACE_EVIDENCE_V1"
MAX_RAW_BYTES = 8 * 1024 * 1024
PAGE = 8
INTERVAL_SECONDS = 300
BACKLOG_INTERVAL_SECONDS = 60
MAX_TICK_SECONDS = 20
SLOT = timedelta(minutes=15)
MAX_SLOTS = 288
ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _id(x):
    return isinstance(x, str) and ID.fullmatch(x) is not None


def _finite(x, lo, hi=None):
    # Core's evidence encoder can stringify Decimal. Never accept booleans,
    # nulls, nonfinite values, or replace missing evidence with zero.
    if type(x) not in (int, float, str):
        return False
    try:
        v = float(x)
    except (ValueError, OverflowError):
        return False
    return math.isfinite(v) and v >= lo and (hi is None or v <= hi)


def _slot(value):
    """Only a field explicitly named slot_start_utc (Core DATETIME) is UTC."""
    if not isinstance(value, str):
        raise ValueError("missing UTC field")
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    elif t.utcoffset() != timedelta(0):
        raise ValueError("non-UTC offset")
    if t.minute % 15 or t.second or t.microsecond:
        raise ValueError("not a quarter boundary")
    return t


def _stage(stages, name):
    found = [s for s in stages if s.get("stage") == name and s.get("status") == "OK"]
    return found[0] if len(found) == 1 else None


def _grid(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_SLOTS or not all(isinstance(r, dict) for r in rows):
        raise ValueError("invalid horizon")
    stamps = [_slot(r.get("slot_start_utc")) for r in rows]
    if any(b-a != SLOT for a,b in zip(stamps,stamps[1:])):
        raise ValueError("non-contiguous UTC horizon")
    return stamps


def _strict_json(raw):
    def no_constant(_):
        raise ValueError("nonfinite JSON")
    def unique(pairs):
        out = {}
        for k,v in pairs:
            if k in out:
                raise ValueError("duplicate key")
            out[k] = v
        return out
    return json.loads(raw.decode("utf-8"), parse_constant=no_constant, object_pairs_hook=unique)


def inspect_trace(raw, attempt_id, run_id):
    """Classify coverage of an exact original trace. Never assert replay-ready.

    Source started_at/created_at may use naive wall time. Do NOT date an HP
    decision from them; only explicitly UTC horizon fields are normalized.
    Full production replay still needs exact build, settings, original forecast
    identity, actuals, and an independent economics/constraint validator.
    """
    try:
        p = _strict_json(raw)
    except (ValueError, UnicodeError, RecursionError):
        return _inspect_payload(None, attempt_id, run_id)
    return _inspect_payload(p, attempt_id, run_id)


def _inspect_payload(p, attempt_id, run_id):
    """Reuse a strictly decoded payload within a single validation task."""
    report = {"trace_quality":"ARCHIVED_INCOMPLETE", "reason":"INVALID_TRACE_JSON",
              "schema_version":None, "slot_count":None, "first_slot_utc":None,
              "last_slot_utc":None, "optimizer_evidence":False,
              "full_replay_status":"NOT_VALIDATED", "source_build":None}
    if not isinstance(p, dict):
        return report
    schema = p.get("schema_version")
    if type(schema) is int and 0 <= schema < 65536:
        report["schema_version"] = schema
    if schema != 1 or type(schema) is not int:
        return dict(report, reason="UNSUPPORTED_TRACE_SCHEMA")
    if (not _id(attempt_id) or not _id(run_id) or p.get("attempt_id") != attempt_id or
        p.get("run_id") != run_id or p.get("status") != "PUBLISHED"):
        return dict(report, reason="TRACE_IDENTITY_MISMATCH")
    stages = p.get("stages")
    if not isinstance(stages,list) or not stages or not all(isinstance(s,dict) for s in stages):
        return dict(report, reason="MISSING_STAGES")
    source,hp = _stage(stages,"INPUTS"),_stage(stages,"HP_ENERGY_INPUT")
    if not source or not hp:
        return dict(report, reason="MISSING_INPUT_STAGE")
    try:
        original,corrected = source.get("rows"),hp.get("rows")
        a,b = _grid(original),_grid(corrected)
    except (ValueError,TypeError,OverflowError):
        return dict(report, reason="INVALID_UTC_GRID")
    if a != b:
        return dict(report, reason="GRID_MISMATCH")
    report.update(slot_count=len(b), first_slot_utc=b[0],last_slot_utc=b[-1])
    for r in chain(original, corrected):
        if r.get("price_source") != "PSE_API" or not all(_finite(r.get(k),-1000,1000) for k in ("price_buy_pln_kwh","price_sell_pln_kwh")):
            return dict(report, reason="MISSING_PRICE_EVIDENCE")
        if not all(_finite(r.get(k),0,1000) for k in ("forecast_pv_total_kwh","forecast_load_kwh")):
            return dict(report, reason="MISSING_PV_LOAD_EVIDENCE")
    if not all(_finite(r.get("forecast_heat_pump_load_kwh"),0,1000) for r in corrected):
        return dict(report, reason="MISSING_HP_EVIDENCE")
    params = source.get("parameters")
    if not isinstance(params,dict) or not _finite(source.get("initial_soc_pct"),0,100):
        return dict(report, reason="MISSING_BATTERY_EVIDENCE")
    bounds = {"battery_capacity_kwh":(.01,10000),"battery_min_soc_pct":(0,100),
              "battery_charge_efficiency":(.01,1),"battery_discharge_efficiency":(.01,1),
              "battery_max_power_kw":(.01,1000),"grid_import_limit_kw":(0,1000)}
    if any(not _finite(params.get(k),*bounds[k]) for k in bounds):
        return dict(report,reason="MISSING_BATTERY_EVIDENCE")
    # Core trace optimizer calls record bound arguments and full flows. We
    # retain all calls, not choose a final optimizer by guessing stage names.
    optimizers = [s for s in stages if s.get("status")=="OK" and
                  isinstance(s.get("optimizer_inputs"),dict) and s["optimizer_inputs"] and
                  isinstance(s.get("optimizer_result"),dict) and
                  isinstance(s["optimizer_result"].get("flows"),list) and
                  len(s["optimizer_result"]["flows"])==len(b)]
    report["optimizer_evidence"] = bool(optimizers)
    if not optimizers:
        return dict(report,reason="MISSING_OPTIMIZER_EVIDENCE")
    if p.get("complete") is not True or p.get("missing_stages") != []:
        return dict(report,reason="CORE_TRACE_NOT_COMPLETE")
    return dict(report,trace_quality="INPUT_EVIDENCE_PRESENT",reason=None)


@dataclass(frozen=True)
class ArchiveEntry:
    attempt_id: str
    run_id: str | None
    source_created_at: datetime
    archived_at: datetime
    raw_bytes: int
    raw_sha256: str
    compressed: bytes
    report: dict

    @classmethod
    def from_row(cls, row, at):
        raw = row["trace_json"].encode("utf-8") if isinstance(row["trace_json"],str) else row["trace_json"]
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_RAW_BYTES or row["status"]!="PUBLISHED" or not _id(row["attempt_id"]):
            raise ValueError("invalid source envelope")
        if len(raw) != row["payload_bytes"]:
            raise ValueError("source byte count mismatch")
        created = row["created_at"]
        if not isinstance(created,datetime) or created.tzinfo is not None:
            raise ValueError("source DATETIME contract")
        return cls(row["attempt_id"],row["run_id"],created,utc(at),len(raw),sha256(raw).hexdigest(),
                   gzip.compress(raw,compresslevel=3,mtime=0),inspect_trace(raw,row["attempt_id"],row["run_id"]))

    def verified_raw(self):
        # Bounded decompression, including corrupted or adversarial archive.
        import io
        with gzip.GzipFile(fileobj=io.BytesIO(self.compressed)) as f:
            raw=f.read(MAX_RAW_BYTES+1)
        if len(raw)!=self.raw_bytes or not 0<len(raw)<=MAX_RAW_BYTES or sha256(raw).hexdigest()!=self.raw_sha256:
            raise ValueError("archive integrity mismatch")
        return raw


class ReplayArchive(Store):
    def pending(self):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"""SELECT p.attempt_id FROM {SOURCE} p LEFT JOIN {TABLE} a ON a.attempt_id=p.attempt_id
                WHERE p.status='PUBLISHED' AND a.attempt_id IS NULL
                AND OCTET_LENGTH(p.trace_json) BETWEEN 1 AND %s
                ORDER BY p.created_at,p.attempt_id LIMIT %s""",(MAX_RAW_BYTES,PAGE))
            return [r["attempt_id"] for r in cur.fetchall()]

    def capture(self, attempt_id, clock=now):
        if not _id(attempt_id):
            raise ValueError("invalid attempt id")
        # A concurrent replay is idempotent and a disappeared source is not
        # reconstructed. Source read and destination INSERT share a transaction.
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"SELECT attempt_id FROM {TABLE} WHERE attempt_id=%s",(attempt_id,))
            if cur.fetchone():return "ALREADY_ARCHIVED"
            cur.execute(f"""SELECT attempt_id,run_id,created_at,status,CAST(trace_json AS BINARY) AS trace_json,OCTET_LENGTH(trace_json) AS payload_bytes
                FROM {SOURCE} WHERE attempt_id=%s AND status='PUBLISHED' AND OCTET_LENGTH(trace_json) BETWEEN 1 AND %s""",
                (attempt_id,MAX_RAW_BYTES))
            row=cur.fetchone()
            if not row:return "SOURCE_UNAVAILABLE"
            entry=ArchiveEntry.from_row(row,clock())
            r=entry.report
            cur.execute(f"""INSERT INTO {TABLE}(attempt_id,run_id,source_created_at,archived_at_utc,
                source_schema_version,archive_contract,trace_quality,reason,first_slot_utc,last_slot_utc,slot_count,
                optimizer_evidence,raw_bytes,compressed_bytes,raw_sha256,trace_gzip)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (entry.attempt_id,entry.run_id,entry.source_created_at,sql(entry.archived_at),r["schema_version"],CONTRACT,
                 r["trace_quality"],r["reason"],sql(r["first_slot_utc"]) if r["first_slot_utc"] else None,
                 sql(r["last_slot_utc"]) if r["last_slot_utc"] else None,r["slot_count"],r["optimizer_evidence"],
                 entry.raw_bytes,len(entry.compressed),entry.raw_sha256,entry.compressed))
        return "ARCHIVED"

    def read_verified(self, attempt_id):
        """Internal read-only extraction for a future offline replay (no web route)."""
        if not _id(attempt_id):
            raise ValueError("invalid attempt id")
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"""SELECT attempt_id,raw_bytes,raw_sha256,compressed_bytes,trace_gzip
                FROM {TABLE} WHERE attempt_id=%s AND raw_bytes BETWEEN 1 AND %s
                AND compressed_bytes=OCTET_LENGTH(trace_gzip)
                AND compressed_bytes BETWEEN 1 AND %s""",(attempt_id,MAX_RAW_BYTES,MAX_RAW_BYTES+65536))
            row=cur.fetchone()
        if row is None:return None
        import io
        with gzip.GzipFile(fileobj=io.BytesIO(row["trace_gzip"])) as f:
            raw=f.read(MAX_RAW_BYTES+1)
        if not 0<len(raw)<=MAX_RAW_BYTES or len(raw)!=row["raw_bytes"] or sha256(raw).hexdigest()!=row["raw_sha256"]:
            raise ValueError("archive integrity mismatch")
        return raw

    def audit_latest(self):
        """One most recently archived record; separate from historical scan."""
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"""SELECT archived_at_utc,attempt_id,run_id FROM {TABLE}
                ORDER BY archived_at_utc DESC,attempt_id DESC LIMIT 1""")
            row = cur.fetchone()
        return ((row["archived_at_utc"], row["attempt_id"]), row["attempt_id"],
                row["run_id"]) if row else None

    def audit_window(self):
        """Bounded keyset scan of the current immutable archive, never raw SQL writes."""
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"SELECT archived_at_utc,attempt_id FROM {TABLE} "
                        "ORDER BY archived_at_utc DESC,attempt_id DESC LIMIT 1")
            row=cur.fetchone()
            if row is None:return None,0
            upper=(row["archived_at_utc"],row["attempt_id"])
            cur.execute(f"SELECT COUNT(*) AS n FROM {TABLE} WHERE archived_at_utc<%s "
                        "OR (archived_at_utc=%s AND attempt_id<=%s)",(upper[0],*upper))
            return upper,int(cur.fetchone()["n"])

    def audit_page(self,upper,after,limit):
        if not 1<=limit<=8:raise ValueError("audit page limit")
        where="(archived_at_utc<%s OR (archived_at_utc=%s AND attempt_id<=%s))"
        params=[upper[0],*upper]
        if after is not None:
            where+=" AND (archived_at_utc>%s OR (archived_at_utc=%s AND attempt_id>%s))"
            params += [after[0],*after]
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"SELECT archived_at_utc,attempt_id,run_id FROM {TABLE} WHERE {where} "
                        "ORDER BY archived_at_utc,attempt_id LIMIT %s",(*params,limit))
            return [((r["archived_at_utc"],r["attempt_id"]),r["attempt_id"],r["run_id"]) for r in cur.fetchall()]

    def summary(self,*,check_sizes=True):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"""SELECT COUNT(*) AS archived,COALESCE(SUM(trace_quality='INPUT_EVIDENCE_PRESENT'),0) AS inputs_present,
                COALESCE(SUM(raw_bytes),0) AS raw_bytes,COALESCE(SUM(compressed_bytes),0) AS compressed_bytes,
                MAX(archived_at_utc) AS last_archived_utc FROM {TABLE}""")
            report=cur.fetchone()
            # A large first backfill must not rescan all pending LONGTEXTs
            # on every page. Count IDs only until the eligible page drains.
            sizes = ",COALESCE(SUM(OCTET_LENGTH(p.trace_json) NOT BETWEEN 1 AND %s),0) AS oversized_pending" if check_sizes else ""
            cur.execute(f"""SELECT COUNT(*) AS pending{sizes}
                FROM {SOURCE} p LEFT JOIN {TABLE} a ON a.attempt_id=p.attempt_id
                WHERE p.status='PUBLISHED' AND a.attempt_id IS NULL""",(MAX_RAW_BYTES,) if check_sizes else ())
            report.update(cur.fetchone())
            report.setdefault("oversized_pending",0 if not report["pending"] else None)
            for k,v in list(report.items()):
                if k!="last_archived_utc" and v is not None:report[k]=int(v)
            if report["last_archived_utc"] is not None:
                report["last_archived_utc"]=report["last_archived_utc"].replace(tzinfo=timezone.utc)
            return report


class ReplayWorker:
    def __init__(self,enabled,store,status,stop,*,clock=now,monotonic=time.monotonic):
        self.enabled,self.store,self.status,self.stop=enabled,store,status,stop
        self.clock,self.monotonic=clock,monotonic
        self.next=None
        self.info={"state":"WAITING" if enabled else "DISABLED","research_only":True,"actuation":False,
                   "archive_contract":CONTRACT,"full_replay_status":"NOT_VALIDATED","source_retention_days":7,
                   "max_raw_bytes":MAX_RAW_BYTES,"next_attempt_utc":None,"error_code":None}
        self.publish()

    def publish(self,**changes):
        self.info.update(changes)
        self.status.update(core_replay_archive=dict(self.info))

    def tick(self):
        if not self.enabled:return
        t=utc(self.clock())
        if self.next is not None and t<self.next:return
        self.next=t+timedelta(seconds=INTERVAL_SECONDS)
        start=self.monotonic()
        copied=unavailable=0
        try:
            self.publish(state="COLLECTING",error_code=None)
            candidates=self.store.pending()
            drained=True
            for attempt_id in candidates:
                if self.stop.is_set() or self.monotonic()-start>=MAX_TICK_SECONDS:
                    drained=False
                    break
                result=self.store.capture(attempt_id,self.clock)
                copied+=result=="ARCHIVED";unavailable+=result=="SOURCE_UNAVAILABLE"
            summary=self.store.summary(check_sizes=drained and len(candidates)<PAGE)
            pending,oversized=summary["pending"],summary["oversized_pending"]
            if pending and (oversized is None or pending>oversized):
                self.next=utc(self.clock())+timedelta(seconds=BACKLOG_INTERVAL_SECONDS)
            state="BACKLOG" if pending else "IDLE"
            if pending and pending==oversized:state="OVERSIZED_PENDING"
            self.publish(state=state,**summary,last_batch_copied=copied,last_batch_source_unavailable=unavailable,
                         checked_at_utc=utc(self.clock()),next_attempt_utc=self.next)
        except Exception:
            # Never log SQL text, trace payload, credentials, or raw exceptions.
            self.publish(state="RETRYING",error_code="CORE_TRACE_ARCHIVE_SQL_OR_DATA_ERROR",next_attempt_utc=self.next,
                         last_batch_copied=copied,last_batch_source_unavailable=unavailable)

    def loop(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(15 if self.enabled else 60)

