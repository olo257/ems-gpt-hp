"""HA restart and native quarter recovery without fabricated minute samples."""
import threading
import tempfile
import unittest
from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

from ems_gpt_hp.learning_app import Collector, Status, ContinuityMonitor, ha_read_fault
from ems_gpt_hp.learning_spool import FileSpool
from ems_gpt_hp.learning_store import DBConfig, Store
from ems_gpt_hp.recorder_recovery import RecoveryWorker, recover_rows, STATS
from ems_gpt_hp.history_seed import FLAG_BRIDGED_SOURCE
from test_learning_app import START, MAPPING, states, options
from test_history_seed import fixture
from test_recorder_recovery import reader, read_reply

Q=timedelta(minutes=15)
H=4*Q

class CollectorRetry(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.spool=FileSpool(self.tmp.name);self.status=Status(self.spool)
        self.t=START;self.stop=threading.Event()
        self.reader=Mock()
        self.c=Collector(options(),self.spool,self.status,self.stop,token="test",
                         state_reader=self.reader,clock=lambda:self.t,wait=self.wait)
    def wait(self,seconds):
        self.t+=timedelta(seconds=seconds)
        return self.stop.is_set()
    def fault(self,code=503):
        return HTTPError("http://supervisor/private",code,"private token",None,None)
    def test_restart_recovers_in_seven_seconds(self):
        self.reader.side_effect=[self.fault(),self.fault(),states(START+timedelta(seconds=7))]
        self.c.tick();self.c.tick()
        self.assertEqual(self.reader.call_count,3)
        self.assertEqual(self.status.get()["collector"],"COLLECTING")
        self.assertEqual(self.status.get()["ha_read_retries"],2)
        self.assertEqual(self.status.get()["last_ha_read_fault"]["code"],"HA_HTTP_503")
        self.assertEqual(self.status.get()["missed_minutes"],0)
        minute,sample=self.spool.peek()
        self.assertEqual(minute,START)
        self.assertIsNotNone(sample)
    def test_persistent_timeout_does_not_spill_into_next_minute(self):
        def read(*a):
            self.t+=timedelta(seconds=10)
            raise TimeoutError("private")
        self.reader.side_effect=read
        with self.assertLogs("ems-gpt-hp",level="WARNING"):self.c.tick()
        self.assertLess(self.t,START+timedelta(minutes=1))
        self.assertEqual(self.spool.peek(),(START,None))
        self.assertEqual(self.status.get()["ha_read_detail"],"HA_TIMEOUT")
        self.assertEqual(self.status.get()["missed_minutes"],1)
    def test_auth_failure_no_retries(self):
        self.reader.side_effect=self.fault(401)
        self.c.tick()
        self.assertEqual(self.reader.call_count,1)
        self.assertEqual(self.status.get()["ha_read_detail"],"HA_HTTP_401")
    def test_invalid_response_not_misclassified_as_restart(self):
        self.reader.side_effect=ValueError("private")
        self.c.tick()
        self.assertEqual(self.reader.call_count,1)
        self.assertEqual(self.status.get()["ha_read_detail"],"HA_INVALID_RESPONSE")
    def test_captured_after_deadline_is_gap(self):
        def read(*a):
            self.t+=timedelta(seconds=51)
            return states(self.t)
        self.reader.side_effect=read
        self.c.tick()
        self.assertEqual(self.spool.peek(),(START,None))
        self.assertEqual(self.status.get()["last_error_code"],"LATE_POLL")
    def test_fixed_diagnostics(self):
        self.assertEqual(ha_read_fault(URLError(TimeoutError())),("HA_TIMEOUT",True))
        self.assertEqual(ha_read_fault(URLError(ConnectionRefusedError())),("HA_CONNECTION",True))
        self.assertEqual(ha_read_fault(ValueError("secret")),("HA_INVALID_RESPONSE",False))

class NativeFastRecovery(unittest.TestCase):
    def test_reader_requests_only_three_five_minute_means(self):
        req=Mock(side_effect=read_reply)
        d,e=reader(req).quarter(START)
        q,h=recover_rows(d,e,START,{"quarters":{START},"hour":False},
                        START+Q+timedelta(minutes=5),quarter_only=True)
        self.assertEqual(len(q),1);self.assertEqual(h,[])
        self.assertNotIn("sample_count",q[0])
        for call in req.call_args_list[:-1]:
            body=call.args[2]
            self.assertEqual(call.args[1],STATS)
            self.assertEqual(body["period"],"5minute")
            self.assertEqual(body["end_time"],(START+Q).isoformat())
    def test_restart_flag_blip_and_real_zero(self):
        d,e=fixture(3);d["hour"]={}
        ms=int(START.timestamp()*1000)+14*60000
        for seq in e.values():
            seq.extend([[ms,"UNKNOWN"],[ms+800,seq[0][1]]])
        q,h=recover_rows(d,e,START,{"quarters":{START},"hour":False},
                         START+Q+timedelta(minutes=5),quarter_only=True)
        self.assertEqual(q[0]["source"],FLAG_BRIDGED_SOURCE)
        self.assertEqual(q[0]["dhw"],0)
        self.assertEqual(h,[])
    def test_unavailable_flag_or_missing_stat_does_not_fabricate(self):
        for fault in ("flag","stat"):
            d,e=fixture(3);d["hour"]={}
            if fault=="flag":e["defrosting_state"].append([int(START.timestamp()*1000)+1000,"UNAVAILABLE"])
            else:d["five"]["electric"]["rows"].pop()
            q,h=recover_rows(d,e,START,{"quarters":{START},"hour":False},START+Q,quarter_only=True)
            self.assertEqual((q,h),([],[]))
    def test_future_and_hour_target_denied(self):
        d,e=fixture(3);d["hour"]={}
        with self.assertRaises(ValueError):
            recover_rows(d,e,START,{"quarters":{START},"hour":False},START,quarter_only=True)
        with self.assertRaises(ValueError):
            recover_rows(d,e,START,{"quarters":{START},"hour":True},START+H,quarter_only=True)
    def test_fast_lane_while_hour_open_and_no_duplicate(self):
        t=START+Q+timedelta(minutes=5)
        status=Status();status.update(database="CONNECTED",finalized_minute_utc=(t-timedelta(minutes=1)).isoformat())
        store=Mock();store.recovery_targets.return_value={}
        store.recovery_quarter_targets.side_effect=[{START},set(),set()]
        store.insert_recovered_history.return_value={"quarters":1,"hours":0}
        r=Mock();d,e=fixture(3);d["hour"]={};r.quarter.return_value=(d,e)
        w=RecoveryWorker(options(),store,status,threading.Event(),reader=r,clock=lambda:t)
        w.tick()
        r.quarter.assert_called_once_with(START,shared=False)
        self.assertEqual(status.get()["recent_recovery"],"IDLE")
        self.assertEqual(status.get()["recovery_imported"],{"quarters":1,"hours":0})
        t+=timedelta(minutes=5);w.tick()
        store.insert_recovered_history.assert_called_once()
    def test_fast_lane_honours_watermark_and_grace(self):
        status=Status();s=Mock();s.recovery_targets.return_value={};s.recovery_quarter_targets.return_value=set();r=Mock()
        t=START+Q+timedelta(minutes=4)
        status.update(database="CONNECTED",finalized_minute_utc=(START+Q-timedelta(minutes=2)).isoformat())
        w=RecoveryWorker(options(),s,status,threading.Event(),reader=r,clock=lambda:t)
        w.tick()
        # Prior-hour checks may run but the just-closed quarter is not eligible.
        self.assertTrue(all(call.args[1]<=START for call in s.recovery_quarter_targets.call_args_list))
        r.quarter.assert_not_called()
    def test_fast_lane_failure_does_not_block_hourly(self):
        t=START+Q+timedelta(minutes=5)
        status=Status();status.update(database="CONNECTED",finalized_minute_utc=(t-timedelta(minutes=1)).isoformat())
        s=Mock();s.recovery_quarter_targets.return_value={START};s.recovery_targets.return_value={}
        r=Mock();r.quarter.side_effect=TimeoutError()
        RecoveryWorker(options(),s,status,threading.Event(),reader=r,clock=lambda:t).tick()
        self.assertEqual(status.get()["recent_recovery_error_code"],"RECORDER_READ_FAILED")
        s.recovery_targets.assert_called_once()

class GapCoverage(unittest.TestCase):
    def setUp(self):
        self.store=Store(DBConfig("localhost",3306,"ems_gpt","hp","test",False))
        self.cursor=Mock();conn=Mock();conn.cursor.return_value=nullcontext(self.cursor)
        self.store.connection=lambda:nullcontext(conn)
        self.start=START;self.end=START+H
        self.raw=[{"minute_start_utc":START+timedelta(minutes=i),"electric":1} for i in range(60) if i!=14]
        self.cont=dict(window_start_utc=self.start,window_end_utc=self.end)
        d,e=fixture(3);d["hour"]={}
        self.recovered=recover_rows(d,e,START,{"quarters":{START},"hour":False},START+Q,quarter_only=True)[0][0]
    def test_covered_raw_gap_is_not_live(self):
        self.cursor.fetchall.side_effect=[self.raw,[],[self.recovered],[]]
        r=self.store.gap_coverage(self.cont,START+2*H,START+H)
        self.assertEqual(r,dict(status="COVERED",affected=1,missing=0,pending=0,live=0,seed=0,recovered=1))
        self.assertTrue(all(c.args[0].startswith("SELECT") for c in self.cursor.execute.call_args_list))
    def test_missing_and_pending(self):
        self.cursor.fetchall.side_effect=[self.raw,[],[],[]]
        r=self.store.gap_coverage(self.cont,START+2*H,START+H)
        self.assertEqual((r["status"],r["missing"]),("MISSING",1))
        self.cursor.fetchall.side_effect=[self.raw]
        r=self.store.gap_coverage(self.cont,START+Q,START+Q)
        self.assertEqual((r["status"],r["pending"]),("PENDING",1))
    def test_target_uses_reliable_recovery_and_never_rewrites(self):
        self.cursor.fetchall.side_effect=[[],[self.recovered],[]]
        self.assertEqual(self.store.recovery_quarter_targets(START,START+2*Q),{START+Q})
        self.assertTrue(all("SELECT" in c.args[0] for c in self.cursor.execute.call_args_list))
    def test_raw_monitor_retains_gap_despite_covered_quarter(self):
        s=Status();store=Mock()
        store.continuity.return_value=dict(latest_minute_utc=START,missing_minutes=1,invalid_co_minutes=0)
        store.gap_coverage.return_value=dict(status="COVERED",affected=1,missing=0,pending=0,recovered=1)
        ContinuityMonitor(options(),store,s,threading.Event(),clock=lambda:START).tick()
        self.assertEqual(s.get()["continuity_status"],"GAPS")
        self.assertEqual(s.get()["gap_coverage"]["recovered"],1)
        store.gap_coverage.side_effect=RuntimeError()
        ContinuityMonitor(options(),store,s,threading.Event(),clock=lambda:START).tick()
        self.assertEqual(s.get()["continuity_status"],"GAPS")
        self.assertEqual(s.get()["gap_coverage"]["status"],"READ_ERROR")
