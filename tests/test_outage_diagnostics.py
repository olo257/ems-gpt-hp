"""Regression cases for minute-budget retries and commit-safe outage diagnostics."""
from contextlib import contextmanager, nullcontext
from datetime import timedelta
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from ems_gpt_hp.learning_app import Collector, SQLWriter, Status, sql_writer_fault
from ems_gpt_hp.learning_spool import FileSpool
from ems_gpt_hp.learning_store import DBConfig, Store
from ems_gpt_hp.recorder_recovery import recover_rows
from test_learning_app import START, options, states
from test_history_seed import fixture

SECOND=timedelta(seconds=1)
MINUTE=timedelta(minutes=1)
QUARTER=15*MINUTE

class RestartBudget(unittest.TestCase):
    def simulate(self,outage,read_latency=0):
        with tempfile.TemporaryDirectory() as tmp:
            spool=FileSpool(tmp);status=Status(spool);stop=threading.Event()
            clock=[START];attempts=[]
            def wait(seconds):
                clock[0]+=seconds*SECOND
                return False
            def read(*args,**kwargs):
                attempts.append(clock[0])
                # The actual HA request only returns if it began after recovery.
                available=clock[0]>=START+outage*SECOND
                clock[0]+=read_latency*SECOND
                if not available:raise HTTPError("http://private",502,"secret",None,None)
                return states(clock[0])
            c=Collector(options(),spool,status,stop,token="test",state_reader=read,
                        clock=lambda:clock[0],wait=wait)
            rows=[]
            for i in range(4):
                clock[0]=START+i*MINUTE
                c.tick()
                minute,sample=spool.peek()
                rows.append((minute,sample))
                spool.acknowledge(minute)
            self.assertEqual(len(rows),4)
            self.assertEqual([m for m,_ in rows],[START+i*MINUTE for i in range(4)])
            for minute,sample in rows:
                if sample is not None:
                    self.assertLessEqual(sample["captured_at_utc"]-minute,50*SECOND)
                    self.assertGreaterEqual(sample["captured_at_utc"],minute)
            self.assertTrue(all((t-START).total_seconds()%60<=35 for t in attempts))
            return rows,attempts,status.get()

    def test_restart_30_seconds(self):
        rows,attempts,s=self.simulate(30)
        self.assertTrue(all(sample is not None for _,sample in rows))
        self.assertEqual(attempts[:6],[START+d*SECOND for d in (0,2,7,17,27,34)])
        self.assertEqual(s["missed_minutes"],0)

    def test_observed_502_window_33_point_719_seconds(self):
        rows,attempts,s=self.simulate(33.719)
        self.assertEqual(rows[0][1]["captured_at_utc"],START+34*SECOND)
        self.assertEqual(s["missed_minutes"],0)

    def test_restart_60_seconds(self):
        rows,_,s=self.simulate(60)
        self.assertEqual([v is None for _,v in rows],[True,False,False,False])
        self.assertEqual(s["missed_minutes"],1)

    def test_restart_90_seconds(self):
        rows,_,s=self.simulate(90)
        self.assertEqual([v is None for _,v in rows],[True,False,False,False])
        self.assertEqual(rows[1][1]["captured_at_utc"],START+MINUTE+34*SECOND)
        self.assertEqual(s["missed_minutes"],1)

    def test_restart_120_seconds(self):
        rows,_,s=self.simulate(120)
        self.assertEqual([v is None for _,v in rows],[True,True,False,False])
        self.assertEqual(s["missed_minutes"],2)

    def test_restart_after_last_start_does_not_invent_minute(self):
        rows,_,s=self.simulate(35)
        self.assertIsNone(rows[0][1]);self.assertEqual(s["missed_minutes"],1)

    def test_slow_requests_still_use_available_budget(self):
        rows,attempts,s=self.simulate(30,read_latency=3)
        self.assertIsNotNone(rows[0][1])
        self.assertLessEqual(rows[0][1]["captured_at_utc"],START+50*SECOND)
        self.assertEqual(s["missed_minutes"],0)


class SQLDiagnostics(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.spool=FileSpool(self.tmp.name);self.status=Status(self.spool)
        self.t=START;self.stop=threading.Event();self.store=Mock()
        self.c=Collector(options(),self.spool,self.status,self.stop,token="test",
                         state_reader=lambda *_:states(self.t),clock=lambda:self.t)
        self.w=SQLWriter(options(),self.store,self.spool,self.status,self.stop,clock=lambda:self.t)

    def test_backup_lock_82_seconds_fifo_replays(self):
        self.c.tick()
        self.store.add_sample.side_effect=Exception(1205,"sensitive SQL")
        with self.assertLogs("ems-gpt-hp",level="WARNING") as logs:self.w.tick()
        self.assertIn("SQL_LOCK_WAIT",str(logs.output));self.assertNotIn("sensitive",str(logs.output))
        self.assertEqual(self.status.get()["writer_fault_status"],"TRANSIENT")
        self.t=START+MINUTE;self.c.tick();self.w.tick()
        self.assertEqual(self.spool.view()["pending_samples"],2)
        self.t=START+82*SECOND;self.store.add_sample.side_effect=None
        with self.assertLogs("ems-gpt-hp",level="INFO") as logs:self.w.tick()
        self.assertIn("elapsed_seconds=82",str(logs.output))
        self.assertEqual(self.spool.view()["pending_samples"],0)
        self.assertEqual([c.args[0]["minute_start_utc"] for c in self.store.add_sample.call_args_list[-2:]],
                         [START,START+MINUTE])
        self.assertIsNone(self.status.get()["writer_fault_status"])
        self.assertEqual(self.status.get()["writer_failure_seconds"],0)

    def test_persistent_after_three_minutes_and_logs_transition(self):
        self.c.tick();self.store.add_sample.side_effect=Exception(2013,"private")
        self.w.tick()
        self.assertEqual(self.status.get()["writer_fault_kind"],"SQL_CONNECTION_INTERRUPTED")
        self.t=START+180*SECOND
        with self.assertLogs("ems-gpt-hp",level="WARNING") as logs:self.w.tick()
        self.assertIn("status=PERSISTENT",str(logs.output))
        self.assertEqual(self.status.get()["writer_failure_since_utc"],START.isoformat())
        self.assertEqual(self.spool.view()["pending_samples"],1)

    def test_schema_permission_is_persistent_immediately(self):
        self.c.tick();self.store.check_schema.side_effect=Exception(1142,"secret")
        self.w.tick()
        self.assertEqual(self.status.get()["writer_fault_status"],"PERSISTENT")
        self.assertEqual(self.status.get()["writer_fault_kind"],"SQL_SCHEMA_OR_PERMISSION")
        self.store.add_sample.assert_not_called()

    def test_timeout_unknown_and_spool_are_distinct(self):
        self.assertEqual(sql_writer_fault("SQL_WRITE_FAILED",TimeoutError()),("SQL_TIMEOUT",True,False))
        self.assertEqual(sql_writer_fault("SQL_WRITE_FAILED",RuntimeError()),("SQL_UNCLASSIFIED",False,False))
        self.assertEqual(sql_writer_fault("SPOOL_ACK_FAILED"),("LOCAL_SPOOL",False,False))
        self.assertEqual(sql_writer_fault("SCHEMA_OR_CONNECTION_ERROR",ValueError()),("SQL_SCHEMA_OR_PERMISSION",False,True))

    def test_failure_age_survives_schema_phase(self):
        self.c.tick();self.store.add_sample.side_effect=Exception(1205,"private")
        self.w.tick();self.t=START+120*SECOND
        self.store.check_schema.side_effect=TimeoutError()
        self.w.tick()
        self.assertEqual(self.status.get()["writer_failure_seconds"],120)
        self.assertEqual(self.status.get()["writer_failure_since_utc"],START.isoformat())


class QuarterCommitLog(unittest.TestCase):
    def setUp(self):
        self.store=Store(DBConfig("localhost",3306,"ems_gpt","hp","test",False))
        self.cur=Mock();self.cur.rowcount=1
        self.conn=Mock();self.conn.cursor.return_value=nullcontext(self.cur)
        d,e=fixture(3);d["hour"]={}
        self.q=recover_rows(d,e,START,{"quarters":{START},"hour":False},
                            START+QUARTER,quarter_only=True)[0]
        self.assertEqual(len(self.q),1)
        class IntegrityError(Exception):pass
        self.duplicate=IntegrityError(1062,"private")
        self.addCleanup(patch.stopall)
        patch.dict(sys.modules,{"pymysql":SimpleNamespace(err=SimpleNamespace(IntegrityError=IntegrityError))}).start()

    def test_exact_slot_logged_only_after_commit(self):
        order=[]
        @contextmanager
        def connection():
            yield self.conn
            order.append("commit")
        self.store.connection=connection
        def log(*args):
            self.assertEqual(order,["commit"])
            order.append("log")
        with patch("ems_gpt_hp.learning_store.LOG.info",side_effect=log) as info:
            self.assertEqual(self.store.insert_recovered_history(self.q,[]),{"quarters":1,"hours":0})
            self.assertEqual(order,["commit","log"])
            self.assertEqual(info.call_args.args[1],START.isoformat())

    def test_duplicate_does_not_claim_recovery(self):
        self.store.connection=lambda:nullcontext(self.conn)
        self.cur.execute.side_effect=self.duplicate
        with patch("ems_gpt_hp.learning_store.LOG.info") as log:
            self.assertEqual(self.store.insert_recovered_history(self.q,[]),{"quarters":0,"hours":0})
            log.assert_not_called()

    def test_rollback_does_not_claim_recovery(self):
        @contextmanager
        def connection():
            yield self.conn
            raise TimeoutError("commit failed")
        self.store.connection=connection
        with patch("ems_gpt_hp.learning_store.LOG.info") as log:
            with self.assertRaises(TimeoutError):self.store.insert_recovered_history(self.q,[])
            log.assert_not_called()
