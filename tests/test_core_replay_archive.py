import copy
from datetime import datetime,timedelta,timezone
import gzip
import json
from hashlib import sha256
import threading
import unittest
from unittest.mock import patch
import uuid

from ems_gpt_hp.core_replay_archive import (
    ArchiveEntry, ReplayWorker, inspect_trace, MAX_RAW_BYTES, PAGE, TABLE, SOURCE,
    INTERVAL_SECONDS, BACKLOG_INTERVAL_SECONDS, CONTRACT,
)
from ems_gpt_hp.learning_app import Status

UTC=timezone.utc
START=datetime(2026,10,25,0,tzinfo=UTC) # Europe/Warsaw fall DST, explicit UTC only
ATTEMPT="dc9f4d0d-c1ba-483e-9928-a280bcc53d18"
RUN="ca37cc9d-0690-4a0b-9eb3-a22069c93c48"


def fixture(n=8,attempt=ATTEMPT,run=RUN):
    original=[]
    for i in range(n):
        t=START+i*timedelta(minutes=15)
        original.append(dict(slot_start_utc=t.replace(tzinfo=None).isoformat(),
            slot_start=t.isoformat(),price_source="PSE_API",price_buy_pln_kwh=.59,
            price_sell_pln_kwh=-.03 if i==0 else .03,forecast_pv_total_kwh=0,
            forecast_load_kwh=.25,buy_window=True,sale_window=False))
    corrected=[dict(r,forecast_pv_total_kwh=.01,forecast_heat_pump_load_kwh=.15) for r in original]
    return dict(schema_version=1,attempt_id=attempt,run_id=run,status="PUBLISHED",
        started_at="2026-10-25T02:10:00",complete=True,missing_stages=[],
        stages=[dict(stage="INPUTS",status="OK",rows=original,
                     parameters=dict(battery_capacity_kwh=15,battery_min_soc_pct=15,
                          battery_charge_efficiency=.9,battery_discharge_efficiency=.95,
                          battery_max_power_kw=5,grid_import_limit_kw=12),initial_soc_pct=47),
                dict(stage="HP_ENERGY_INPUT",status="OK",rows=corrected),
                dict(stage="PRIMARY_BUY",status="OK",optimizer_inputs=dict(initial_soc_pct=47, rows=corrected),
                     optimizer_result=dict(flows=[dict(soc_end_pct=47) for r in corrected]))])


def raw(p):return json.dumps(p,ensure_ascii=False).encode()


def row(p, **changes):
    body=raw(p)
    return dict(dict(attempt_id=p["attempt_id"],run_id=p["run_id"],status="PUBLISHED",
        trace_json=body.decode(),payload_bytes=len(body),created_at=datetime(2026,10,25,2,11)),**changes)


class TraceQuality(unittest.TestCase):
    def inspect(self,p):return inspect_trace(raw(p),ATTEMPT,RUN)
    def test_valid_dst_grid_and_no_replay_claim(self):
        r=self.inspect(fixture())
        self.assertEqual(r["trace_quality"],"INPUT_EVIDENCE_PRESENT")
        self.assertEqual(r["slot_count"],8)
        self.assertEqual(r["first_slot_utc"],START)
        self.assertEqual(r["last_slot_utc"],START+timedelta(minutes=105))
        self.assertTrue(r["optimizer_evidence"])
        self.assertIsNone(r["source_build"])
        self.assertEqual(r["full_replay_status"],"NOT_VALIDATED")

    def test_negative_prices_and_zero_pv_are_valid(self):
        self.assertEqual(self.inspect(fixture())["trace_quality"],"INPUT_EVIDENCE_PRESENT")

    def test_bad_json_and_duplicate(self):
        for body in (b"{}",b"[1]",b"not json",b'{"schema_version":1,"schema_version":2}',b'{"foo":NaN}',b'\xff'):
            with self.subTest(body=body):
                self.assertEqual(inspect_trace(body,ATTEMPT,RUN)["trace_quality"],"ARCHIVED_INCOMPLETE")

    def test_unknown_schema(self):
        for v in (None,2,True,"1"):
            p=fixture();p["schema_version"]=v
            self.assertEqual(self.inspect(p)["reason"],"UNSUPPORTED_TRACE_SCHEMA")

    def test_identity_fail_closed(self):
        for k,v in (("attempt_id",RUN),("run_id",ATTEMPT),("status","REJECTED")):
            p=fixture();p[k]=v
            self.assertEqual(self.inspect(p)["reason"],"TRACE_IDENTITY_MISMATCH")

    def test_repeated_stage_rejected(self):
        p=fixture();p["stages"].append(copy.deepcopy(p["stages"][0]))
        self.assertEqual(self.inspect(p)["reason"],"MISSING_INPUT_STAGE")

    def test_missing_stage(self):
        p=fixture();p["stages"].pop(1)
        self.assertEqual(self.inspect(p)["reason"],"MISSING_INPUT_STAGE")

    def test_no_local_time_fallback(self):
        p=fixture();del p["stages"][0]["rows"][0]["slot_start_utc"]
        self.assertEqual(self.inspect(p)["reason"],"INVALID_UTC_GRID")

    def test_utc_gap_duplicate_offset_and_partial(self):
        for stamp in ("2026-10-25T00:00:00","2026-10-25T00:15:00+02:00","2026-10-25T00:16:00","2026-10-25T00:30:00"):
            p=fixture();p["stages"][1]["rows"][1]["slot_start_utc"]=stamp
            self.assertEqual(self.inspect(p)["reason"],"INVALID_UTC_GRID")

    def test_grid_mismatch(self):
        p=fixture();p["stages"][1]["rows"].pop()
        self.assertEqual(self.inspect(p)["reason"],"GRID_MISMATCH")

    def test_missing_price(self):
        p=fixture();p["stages"][0]["rows"][0]["price_sell_pln_kwh"]=None
        self.assertEqual(self.inspect(p)["reason"],"MISSING_PRICE_EVIDENCE")
        p=fixture();p["stages"][0]["rows"][0]["price_source"]="FALLBACK"
        self.assertEqual(self.inspect(p)["reason"],"MISSING_PRICE_EVIDENCE")

    def test_decimal_string_and_zero(self):
        p=fixture();p["stages"][1]["rows"][0]["forecast_heat_pump_load_kwh"]="0.0"
        self.assertEqual(self.inspect(p)["trace_quality"],"INPUT_EVIDENCE_PRESENT")

    def test_missing_pv_or_load_not_zero(self):
        for key in ("forecast_pv_total_kwh","forecast_load_kwh"):
            p=fixture();p["stages"][1]["rows"][0][key]=None
            self.assertEqual(self.inspect(p)["reason"],"MISSING_PV_LOAD_EVIDENCE")

    def test_invalid_co_not_zero(self):
        for x in (None,False,"NaN","Inf",-.01):
            p=fixture();p["stages"][1]["rows"][0]["forecast_heat_pump_load_kwh"]=x
            self.assertEqual(self.inspect(p)["reason"],"MISSING_HP_EVIDENCE")

    def test_missing_soc_and_battery_parameters(self):
        p=fixture();p["stages"][0]["initial_soc_pct"]=None
        self.assertEqual(self.inspect(p)["reason"],"MISSING_BATTERY_EVIDENCE")
        p=fixture();p["stages"][0]["parameters"]["battery_charge_efficiency"]=1.1
        self.assertEqual(self.inspect(p)["reason"],"MISSING_BATTERY_EVIDENCE")

    def test_no_optimizer_evidence(self):
        p=fixture();p["stages"][-1]["optimizer_result"]["flows"].pop()
        self.assertEqual(self.inspect(p)["reason"],"MISSING_OPTIMIZER_EVIDENCE")

    def test_incomplete_core(self):
        p=fixture();p["missing_stages"]=["VALIDATE"];p["complete"]=False
        self.assertEqual(self.inspect(p)["reason"],"CORE_TRACE_NOT_COMPLETE")

    def test_bound(self):
        p=fixture(289)
        self.assertEqual(self.inspect(p)["reason"],"INVALID_UTC_GRID")


class ArchiveIntegrity(unittest.TestCase):
    def test_binary_source_matches_text_exactly(self):
        p=fixture();p["note"]="żółć"
        r=row(p);binary=dict(r,trace_json=r["trace_json"].encode())
        a,b=ArchiveEntry.from_row(r,START),ArchiveEntry.from_row(binary,START)
        self.assertEqual(a,b)
        self.assertEqual(b.verified_raw(),binary["trace_json"])

    def test_exact_original_bytes_and_clock(self):
        p=fixture();p["note"]="żółć";r=row(p)
        e=ArchiveEntry.from_row(r,START)
        self.assertEqual(e.verified_raw(),r["trace_json"].encode())
        self.assertEqual(e.raw_sha256,sha256(e.verified_raw()).hexdigest())
        self.assertEqual(e.source_created_at,r["created_at"])
        self.assertEqual(e.archived_at,START)
        self.assertLess(len(e.compressed),e.raw_bytes)

    def test_malformed_trace_preserves_evidence(self):
        r=row(fixture(),trace_json="not json",payload_bytes=8)
        e=ArchiveEntry.from_row(r,START)
        self.assertEqual(e.verified_raw(),b"not json")
        self.assertEqual(e.report["trace_quality"],"ARCHIVED_INCOMPLETE")

    def test_wrong_envelope(self):
        for changes in (dict(payload_bytes=0),dict(status="REJECTED"),dict(attempt_id="invalid"),
                        dict(created_at=START),dict(trace_json="")):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):ArchiveEntry.from_row(row(fixture(),**changes),START)

    def test_naive_archive_time_rejected(self):
        with self.assertRaises(ValueError):ArchiveEntry.from_row(row(fixture()),START.replace(tzinfo=None))

    def test_oversize_raw_guard(self):
        r=row(fixture(),trace_json="x"*(MAX_RAW_BYTES+1),payload_bytes=MAX_RAW_BYTES+1)
        with self.assertRaises(ValueError):ArchiveEntry.from_row(r,START)

    def test_integrity_on_corrupted_blob(self):
        from dataclasses import replace
        e=ArchiveEntry.from_row(row(fixture()),START)
        for other in (replace(e,raw_sha256="0"*64),replace(e,raw_bytes=e.raw_bytes-1),
                      replace(e,compressed=gzip.compress(b"altered"))):
            with self.assertRaises(ValueError):other.verified_raw()


class Clock:
    def __init__(self):self.t=START
    def __call__(self):return self.t


class FakeStore:
    def __init__(self,n=3,oversized=0):
        self.ids=[str(uuid.uuid4()) for _ in range(n)];self.oversized=oversized;self.saved=set()
        self.calls=0;self.error=False;self.disappeared=None;self.summary_checks=[]
    def pending(self):
        self.calls+=1
        if self.error:raise RuntimeError("sensitive exception must not surface")
        return [i for i in self.ids if i not in self.saved][:PAGE]
    def capture(self,i,clock):
        if i==self.disappeared:
            self.ids.remove(i);return "SOURCE_UNAVAILABLE"
        if i in self.saved:return "ALREADY_ARCHIVED"
        self.saved.add(i);return "ARCHIVED"
    def summary(self,*,check_sizes=True):
        self.summary_checks.append(check_sizes)
        return dict(archived=len(self.saved),inputs_present=len(self.saved),raw_bytes=100*len(self.saved),
            compressed_bytes=10*len(self.saved),last_archived_utc=START if self.saved else None,
            pending=len(self.ids)-len(self.saved)+self.oversized,oversized_pending=self.oversized if check_sizes else None)


class WorkerTests(unittest.TestCase):
    def test_config_opt_in(self):
        from test_learning_app import options
        self.assertFalse(options().core_replay_enabled)
        self.assertTrue(options(core_replay_enabled=True).core_replay_enabled)
        with self.assertRaises(ValueError):options(core_replay_enabled="true")

    def make(self,store,enabled=True,monotonic=lambda:0):
        c=Clock();s=Status();stop=threading.Event()
        w=ReplayWorker(enabled,store,s,stop,clock=c,monotonic=monotonic)
        return w,c,s,stop
    def test_disabled_no_queries(self):
        store=FakeStore();w,c,s,_=self.make(store,False);w.tick()
        self.assertEqual(store.calls,0);self.assertEqual(s.get()["core_replay_archive"]["state"],"DISABLED")
    def test_one_archive_idempotent_after_restart(self):
        store=FakeStore();w,c,s,_=self.make(store);w.tick();w.tick()
        self.assertEqual(store.calls,1)
        self.assertEqual(len(store.saved),3)
        w,c,s,_=self.make(store);w.tick()
        self.assertEqual(s.get()["core_replay_archive"]["last_batch_copied"],0)
        self.assertEqual(s.get()["core_replay_archive"]["state"],"IDLE")
    def test_backlog_bounded_retry(self):
        store=FakeStore(PAGE+1);w,c,s,_=self.make(store);w.tick()
        self.assertEqual(len(store.saved),PAGE)
        self.assertEqual(store.summary_checks,[False])
        self.assertIsNone(s.get()["core_replay_archive"]["oversized_pending"])
        self.assertEqual(s.get()["core_replay_archive"]["state"],"BACKLOG")
        c.t+=timedelta(seconds=BACKLOG_INTERVAL_SECONDS);w.tick()
        self.assertEqual(len(store.saved),PAGE+1)
        self.assertEqual(store.summary_checks,[False,True])
    def test_oversize_does_not_block_normal(self):
        store=FakeStore(1,oversized=2);w,c,s,_=self.make(store);w.tick()
        self.assertEqual(len(store.saved),1)
        self.assertEqual(s.get()["core_replay_archive"]["state"],"OVERSIZED_PENDING")
        self.assertEqual(s.get()["core_replay_archive"]["oversized_pending"],2)
    def test_disappeared_source_not_invented(self):
        store=FakeStore(2);store.disappeared=store.ids[0];w,c,s,_=self.make(store);w.tick()
        self.assertEqual(len(store.saved),1)
        self.assertEqual(s.get()["core_replay_archive"]["last_batch_source_unavailable"],1)
    def test_fault_isolated_and_recovers(self):
        store=FakeStore();store.error=True;w,c,s,_=self.make(store);w.tick()
        self.assertEqual(s.get()["core_replay_archive"]["state"],"RETRYING")
        self.assertNotIn("sensitive",str(s.get()))
        self.assertEqual(s.get()["collector"],"WAITING")
        self.assertEqual(s.get()["database"],"WAITING_SCHEMA")
        store.error=False;c.t+=timedelta(seconds=INTERVAL_SECONDS);w.tick()
        self.assertEqual(s.get()["core_replay_archive"]["state"],"IDLE")
    def test_stop_and_soft_budget(self):
        store=FakeStore();w,c,s,stop=self.make(store);stop.set();w.tick()
        self.assertEqual(len(store.saved),0)
        ticks=iter([0,21]);w,c,s,_=self.make(store,monotonic=lambda:next(ticks));w.tick()
        self.assertEqual(len(store.saved),0)
        self.assertEqual(s.get()["core_replay_archive"]["state"],"BACKLOG")


if __name__=="__main__":unittest.main()

