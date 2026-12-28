"""Regression tests for independent collection and commit-safe rollups."""
import threading
import tempfile
import unittest
from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import Mock, patch
from ems_gpt_hp.learning_app import Collector, SQLWriter, ContinuityMonitor, ResearchWorker, Status
from ems_gpt_hp.learning_store import DBConfig, Store
from ems_gpt_hp.learning_spool import FileSpool, SpoolFull
from ems_gpt_hp.learning_data import aggregate_slot
from test_learning_app import START, TZ, MAPPING, minutes, options, states


class Clock:
    def __init__(self, value=START):
        self.value=value
    def __call__(self):
        return self.value
    def forward(self, **kw):
        self.value+=timedelta(**kw)


def research_store():
    s=Mock()
    s.materialize.return_value={"caught_up":True,"processed":0}
    s.latest_run.return_value={"finished_at_utc":START,"status":"INSUFFICIENT_HISTORY"}
    s.seed_counts.return_value={}
    s.latest_forecast_batch.return_value={"issued_at_utc":START,"status":"RESEARCH_COMPLETE",
                                         "model_kind":"QUARTER_HOUR_CO_0.5.2"}
    return s


class CollectorRegression(unittest.TestCase):
    def setUp(self):
        self.clock=Clock();self.store=research_store();self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.spool=FileSpool(self.tmp.name);self.status=Status(self.spool);self.stop=threading.Event()
        self.reader=Mock(side_effect=lambda *_:states(self.clock()))
        self.c=Collector(options(),self.spool,self.status,self.stop,token="test",state_reader=self.reader,clock=self.clock)
        self.w=SQLWriter(options(),self.store,self.spool,self.status,self.stop,clock=self.clock)
        self.r=ResearchWorker(options(),self.store,self.status,self.stop,clock=self.clock)

    def collect(self):
        self.c.tick();self.w.tick()

    def test_collection_does_not_run_research_or_monitor_queries(self):
        for i in range(15):
            self.collect();self.clock.forward(minutes=1)
        self.assertEqual(self.store.add_sample.call_count,15)
        self.store.materialize.assert_not_called()
        self.store.quarters.assert_not_called()
        self.store.continuity.assert_not_called()
        self.assertEqual(self.status.get()["finalized_minute_utc"],(self.clock()-timedelta(minutes=1)).isoformat())

    def test_slow_learning_cannot_block_next_hour_of_collection(self):
        self.collect()
        self.store.latest_run.return_value=None
        entered=threading.Event();release=threading.Event()
        def learn(*_):
            entered.set()
            if not release.wait(5):raise AssertionError("collector blocked")
            return {"status":"INSUFFICIENT_HISTORY"},[]
        with patch("ems_gpt_hp.learning_app.evaluate_learning",side_effect=learn):
            worker=threading.Thread(target=self.r.tick)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                for i in range(1,61):
                    self.clock.forward(minutes=1);self.collect()
                self.assertEqual(self.store.add_sample.call_count,61)
                self.assertEqual(self.status.get()["missed_minutes"],0)
                self.assertTrue(worker.is_alive())
                # SQL monitoring remains independent even during learning.
                self.store.continuity.return_value=dict(latest_minute_utc=self.clock(),missing_minutes=0,invalid_co_minutes=0)
                ContinuityMonitor(options(),self.store,self.status,self.stop,clock=self.clock).tick()
                self.assertEqual(self.status.get()["continuity_status"],"OK")
            finally:
                release.set();worker.join(5)
            self.assertFalse(worker.is_alive())
            self.store.record_learning.assert_called_once()
            self.store.record_forecast.assert_not_called()

    def test_seed_retry_not_repeated_if_forecast_deferred_to_next_quarter(self):
        self.collect()
        self.store.seed_counts.return_value={"quarters":672}
        self.store.latest_forecast_batch.return_value={"issued_at_utc":START,"status":"INSUFFICIENT_HISTORY",
                                                       "model_kind":"QUARTER_HOUR_CO_0.5.2"}
        def learn(*_):
            self.clock.forward(minutes=15)
            return {"status":"INSUFFICIENT_HISTORY"},[]
        with patch("ems_gpt_hp.learning_app.evaluate_learning",side_effect=learn), patch(
                "ems_gpt_hp.learning_app.evaluate_quarterly",return_value={"status":"INSUFFICIENT_HISTORY","steps":[]}):
            self.r.tick()
            self.assertEqual(self.status.get()["research"],"WAITING_ROLLUP")
            self.store.record_learning.assert_called_once()
            self.store.record_forecast.assert_not_called()
            self.collect()
            self.r.tick()
            self.store.record_learning.assert_called_once()
            self.store.record_forecast.assert_called_once()

    def test_slow_forecast_cannot_block_collection(self):
        self.collect()
        self.store.latest_forecast_batch.return_value=None
        entered=threading.Event();release=threading.Event()
        def forecast(*_):
            entered.set()
            if not release.wait(5):raise AssertionError("collector blocked")
            return {"status":"RESEARCH_COMPLETE","steps":[]}
        with patch("ems_gpt_hp.learning_app.evaluate_quarterly",side_effect=forecast):
            worker=threading.Thread(target=self.r.tick);worker.start()
            try:
                self.assertTrue(entered.wait(2))
                for i in range(1,5):
                    self.clock.forward(minutes=1);self.collect()
                self.assertEqual(self.store.add_sample.call_count,5)
                self.assertEqual(self.status.get()["missed_minutes"],0)
            finally:release.set();worker.join(5)
            self.assertFalse(worker.is_alive())
            self.store.record_forecast.assert_called_once()

    def test_rollup_watermark_only_after_commit(self):
        for i in range(14):
            self.collect();self.clock.forward(minutes=1)
        entered=threading.Event();release=threading.Event()
        def held_write(_):
            entered.set()
            if not release.wait(5):raise AssertionError("blocked")
            return 1
        self.store.add_sample.side_effect=held_write
        self.c.tick()
        thread=threading.Thread(target=self.w.tick);thread.start()
        try:
            self.assertTrue(entered.wait(2))
            self.clock.forward(minutes=1)
            self.r.tick()
            self.assertEqual(self.status.get()["research"],"WAITING_ROLLUP")
            self.assertEqual(self.store.materialize.call_args.kwargs["finalized_through"],START+timedelta(minutes=14))
            self.store.latest_run.assert_not_called()
        finally:release.set();thread.join(5)
        self.assertFalse(thread.is_alive())
        self.r.tick()
        self.assertEqual(self.store.materialize.call_args.kwargs["finalized_through"],START+timedelta(minutes=15))
        self.assertEqual(self.status.get()["research"],"IDLE")

    def test_ha_read_fault_logged_without_secret_and_recovers(self):
        self.reader.side_effect=RuntimeError("private token")
        with self.assertLogs("ems-gpt-hp",level="WARNING") as logs:self.collect()
        self.assertIn("HA_READ_FAILED",logs.output[0]);self.assertNotIn("private token",str(logs.output))
        self.store.add_sample.assert_not_called()
        self.assertEqual(self.status.get()["missed_minutes"],1)
        self.assertEqual(self.status.get()["database"],"CONNECTED")
        self.clock.forward(minutes=1);self.reader.side_effect=lambda *_:states(self.clock());self.collect()
        self.assertEqual(self.status.get()["collector"],"COLLECTING")
        self.assertIsNone(self.status.get()["last_error_code"])
        self.assertEqual(self.store.add_sample.call_count,1)

    def test_sql_failure_recovers_and_replays_original_capture(self):
        self.store.add_sample.side_effect=RuntimeError("private password")
        with self.assertLogs("ems-gpt-hp",level="WARNING") as logs:self.collect()
        self.assertIn("SQL_WRITE_FAILED",logs.output[0]);self.assertNotIn("private password",str(logs.output))
        self.assertEqual(self.status.get()["database"],"WRITE_ERROR")
        self.assertEqual(self.spool.view()["pending_samples"],1)
        self.assertIsNone(self.status.get()["finalized_minute_utc"])
        self.r.tick();self.store.materialize.assert_not_called()
        self.clock.forward(minutes=1);self.store.add_sample.side_effect=None;self.collect()
        self.assertEqual(self.store.check_schema.call_count,2)
        self.assertEqual(self.status.get()["database"],"CONNECTED")
        self.assertEqual([c.args[0]["minute_start_utc"] for c in self.store.add_sample.call_args_list],
                         [START,START,START+timedelta(minutes=1)])
        self.assertEqual(self.status.get()["missed_minutes"],0)
        self.assertEqual(self.spool.view()["pending_samples"],0)

    def test_sql_writer_blocked_does_not_block_capture_across_quarter(self):
        self.c.tick()
        entered=threading.Event();release=threading.Event()
        def blocked(_):
            entered.set()
            if not release.wait(5):raise AssertionError("collector blocked")
            return 1
        self.store.add_sample.side_effect=blocked
        worker=threading.Thread(target=self.w.tick);worker.start()
        try:
            self.assertTrue(entered.wait(2))
            for i in range(1,16):self.clock.forward(minutes=1);self.c.tick()
            self.assertEqual(self.spool.view()["pending_samples"],16)
            self.assertEqual(self.reader.call_count,16)
            self.assertEqual(self.status.get()["missed_minutes"],0)
            self.assertIsNone(self.status.get()["finalized_minute_utc"])
            self.r.tick();self.store.materialize.assert_not_called()
        finally:release.set();worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.spool.view()["pending_samples"],0)
        self.assertEqual(self.store.add_sample.call_count,16)
        self.assertEqual(self.status.get()["finalized_minute_utc"],self.clock().isoformat())

    def test_restart_after_failed_sql_keeps_original_samples(self):
        self.store.add_sample.side_effect=RuntimeError("unavailable")
        self.collect()
        self.clock.forward(minutes=1);self.c.tick()
        restored=FileSpool(self.tmp.name);status=Status(restored)
        restarted=Collector(options(),restored,status,self.stop,token="test",state_reader=self.reader,clock=self.clock)
        restarted.tick() # same minute must not double-poll following restart
        self.assertEqual(self.reader.call_count,2)
        self.store.add_sample.side_effect=None
        SQLWriter(options(),self.store,restored,status,self.stop,clock=self.clock).tick()
        self.assertEqual(restored.view()["pending_samples"],0)
        self.assertEqual(status.get()["finalized_minute_utc"],self.clock().isoformat())
        self.assertEqual(self.store.add_sample.call_args_list[-2].args[0]["captured_at_utc"],START)
        self.assertEqual(FileSpool(self.tmp.name).last_attempted(),self.clock())

    def test_commit_ambiguous_retry_does_not_change_original_sample(self):
        committed={}
        def commit_then_disconnect(row):
            committed.setdefault(row["minute_start_utc"],row)
            raise TimeoutError("reply lost")
        self.store.add_sample.side_effect=commit_then_disconnect;self.collect()
        self.assertEqual(self.spool.view()["pending_samples"],1)
        self.assertIsNone(self.status.get()["finalized_minute_utc"])
        self.store.add_sample.side_effect=lambda row:committed.setdefault(row["minute_start_utc"],row)
        self.w.tick()
        self.assertEqual(len(committed),1)
        self.assertEqual(self.store.add_sample.call_args_list[0].args[0],self.store.add_sample.call_args_list[1].args[0])
        self.assertEqual(self.spool.view()["pending_samples"],0)

    def test_90_minute_outage_recovers_all_observations(self):
        self.store.check_schema.side_effect=RuntimeError("locked")
        for _ in range(90):self.collect();self.clock.forward(minutes=1)
        self.assertEqual(self.reader.call_count,90);self.assertEqual(self.spool.view()["pending_samples"],90)
        self.assertEqual(self.status.get()["missed_minutes"],0);self.store.add_sample.assert_not_called()
        self.store.check_schema.side_effect=None;self.w.tick()
        self.assertEqual(self.store.add_sample.call_count,90)
        self.assertEqual([c.args[0]["minute_start_utc"] for c in self.store.add_sample.call_args_list],
                         [START+timedelta(minutes=i) for i in range(90)])
        self.assertEqual(self.spool.view()["pending_samples"],0)
        for i in range(6):
            q=aggregate_slot([c.args[0] for c in self.store.add_sample.call_args_list[15*i:15*(i+1)]],START+timedelta(minutes=15*i))
            self.assertAlmostEqual(q["co_electric_kwh"],0.3)

    def test_skipped_minutes_count_without_replay(self):
        self.collect()
        self.clock.forward(minutes=4)
        with self.assertLogs("ems-gpt-hp",level="WARNING") as logs:self.collect()
        self.assertIn("COLLECTOR_OVERRUN",str(logs.output))
        self.assertEqual(self.status.get()["missed_minutes"],3)
        self.assertEqual(self.store.add_sample.call_count,2)
        self.assertEqual(self.status.get()["finalized_minute_utc"],self.clock().isoformat())

    def test_late_capture_not_relabelled(self):
        def slow(*_):
            self.clock.forward(seconds=51)
            return states(self.clock())
        self.reader.side_effect=slow
        with self.assertLogs("ems-gpt-hp",level="WARNING"):self.collect()
        self.store.add_sample.assert_not_called()
        self.assertEqual(self.status.get()["last_error_code"],"LATE_POLL")
        self.assertEqual(self.status.get()["finalized_minute_utc"],START.isoformat())

    def test_research_fault_does_not_overwrite_collector_health(self):
        self.collect();self.store.materialize.side_effect=RuntimeError("private")
        with self.assertLogs("ems-gpt-hp",level="WARNING") as logs:self.r.tick()
        self.assertNotIn("private",str(logs.output))
        s=self.status.get()
        self.assertEqual(s["research_error_code"],"SQL_OR_LEARNING")
        self.assertEqual(s["database"],"CONNECTED")
        self.assertEqual(s["collector"],"COLLECTING");self.assertIsNone(s["last_error_code"])
        self.clock.forward(minutes=1);self.collect()
        self.assertEqual(self.store.add_sample.call_count,2)

    def test_15_real_minutes_still_required_and_zero_remains_zero(self):
        q=aggregate_slot(minutes(values={"electric":0,"heat":0,"freq":0}),START)
        self.assertEqual(q["co_electric_kwh"],0)
        q=aggregate_slot(minutes(n=14),START)
        self.assertIsNone(q["co_electric_kwh"])

    def test_clock_rewind_does_not_reopen_finalized_minute(self):
        self.collect();self.clock.forward(minutes=1);self.collect()
        self.clock.forward(minutes=-1);self.collect()
        self.assertEqual(self.store.add_sample.call_count,2)
        self.assertEqual(self.status.get()["finalized_minute_utc"],(START+timedelta(minutes=1)).isoformat())


class MonitoringRegression(unittest.TestCase):
    def setUp(self):
        self.clock=Clock();self.store=Mock();self.status=Status();self.stop=threading.Event()
        self.m=ContinuityMonitor(options(),self.store,self.status,self.stop,clock=self.clock)
    def data(self,latest=START,missing=0,invalid=0):
        self.store.continuity.return_value=dict(latest_minute_utc=latest,missing_minutes=missing,invalid_co_minutes=invalid)
    def test_monitor_healthy_gaps_outage_recovery(self):
        self.data();self.m.tick()
        self.assertEqual(self.status.get()["continuity_status"],"OK")
        self.data(missing=2)
        with self.assertLogs("ems-gpt-hp",level="WARNING"):self.m.tick()
        self.assertEqual(self.status.get()["continuity_status"],"GAPS")
        self.clock.forward(minutes=3)
        with self.assertLogs("ems-gpt-hp",level="WARNING"):self.m.tick()
        self.assertEqual(self.status.get()["continuity_status"],"OUTAGE")
        self.data(latest=self.clock());self.m.tick()
        self.assertEqual(self.status.get()["continuity_status"],"OK")
    def test_zero_missing_but_invalid_co_warns(self):
        self.data(invalid=1)
        with self.assertLogs("ems-gpt-hp",level="WARNING"):self.m.tick()
        self.assertEqual(self.status.get()["continuity_status"],"GAPS")
    def test_empty_db_start_grace_then_alarm(self):
        self.data(latest=None,missing=60);self.m.tick()
        self.assertEqual(self.status.get()["continuity_status"],"STARTING")
        self.clock.forward(minutes=3)
        with self.assertLogs("ems-gpt-hp",level="WARNING"):self.m.tick()
        self.assertEqual(self.status.get()["continuity_status"],"OUTAGE")
    def test_monitor_read_error_clears_previous_result(self):
        self.data();self.m.tick()
        self.store.continuity.side_effect=RuntimeError("private")
        with self.assertLogs("ems-gpt-hp",level="WARNING") as logs:self.m.tick()
        self.assertNotIn("private",str(logs.output))
        self.assertIsNone(self.status.get()["continuity"])
        self.assertEqual(self.status.get()["continuity_status"],"READ_ERROR")
        self.assertEqual(self.status.get()["database"],"WAITING_SCHEMA")
    def test_monitor_never_completed_first_query_is_stale(self):
        self.clock.forward(minutes=4)
        self.assertEqual(self.status.view(self.clock())["continuity_status"],"MONITOR_STALE")

    def test_monitor_stale_in_api_snapshot(self):
        self.data();self.m.tick();self.clock.forward(minutes=4)
        view=self.status.view(self.clock())
        self.assertEqual(view["continuity_status"],"MONITOR_STALE")
        self.assertIsNone(view["continuity"])
    def test_sql_monitor_query_counts_only_live_rows_and_grace(self):
        cur=Mock();cur.__enter__=Mock(return_value=cur);cur.__exit__=Mock(return_value=False)
        cur.fetchone.side_effect=[{"n":59,"invalid_co":2},{"latest":START.replace(tzinfo=None)}]
        conn=Mock();conn.cursor.return_value=cur
        s=Store(DBConfig("localhost",3306,"ems_gpt","hp","test",False))
        s.connection=lambda:nullcontext(conn)
        data=s.continuity(START+timedelta(seconds=30))
        self.assertEqual(data["missing_minutes"],1)
        self.assertEqual(data["invalid_co_minutes"],2)
        self.assertEqual(data["window_end_utc"],START-timedelta(minutes=1))
        self.assertEqual(data["window_start_utc"],START-timedelta(minutes=61))
        for call in cur.execute.call_args_list:
            self.assertIn("ems_gpt_hp_samples",call.args[0]);self.assertNotIn("history",call.args[0])
