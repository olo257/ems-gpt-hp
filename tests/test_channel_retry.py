"""Partial HA read regressions: no cross-minute or synthetic observations."""
import json
import tempfile
import threading
import unittest
from datetime import timedelta
from unittest.mock import Mock
from ems_gpt_hp.learning_app import Collector, Status
from ems_gpt_hp.learning_data import NUMERIC, FLAGS
from ems_gpt_hp.learning_spool import FileSpool
from test_learning_app import START, MAPPING, states, options

class ChannelRetry(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.clock=START;self.stop=threading.Event()
        self.spool=FileSpool(self.tmp.name);self.status=Status(self.spool)
        self.calls=[]
    def run_capture(self,initial,follow,*,opts=None,offset=0):
        self.clock=START+timedelta(seconds=offset)
        def wait(seconds):
            self.clock+=timedelta(seconds=seconds)
            return self.stop.is_set()
        def read(token,mapping,**kwargs):
            self.calls.append((self.clock,kwargs.get("skip",frozenset())))
            if len(self.calls)==1:return initial(self.clock)
            result=follow(self.clock,len(self.calls)-1)
            return [r for r in result if r["entity_id"] in {mapping[k] for k in mapping if k not in kwargs.get("skip",())}]
        self.c=Collector(opts or options(),self.spool,self.status,self.stop,token="test",clock=lambda:self.clock,wait=wait,state_reader=read)
        self.c.tick()
        return self.spool.peek()[1]
    def incident(self,row,key="electric"):
        return json.loads(row["quality_json"])["channel_read"]["channels"][key]
    def test_unknown_recovers_after_seven_seconds_and_other_values_retained(self):
        row=self.run_capture(lambda t:states(t,{"electric":"unknown","heat":3}),
            lambda t,n:states(t,{"electric":"unknown" if n==1 else .48,"heat":6}))
        self.assertEqual(row["electric"],.48);self.assertEqual(row["heat"],3)
        self.assertEqual(row["captured_at_utc"],START)
        self.assertEqual(row["numeric_present"],len(NUMERIC))
        self.assertEqual(self.incident(row),{"entity_id":MAPPING["electric"],"reason":"UNKNOWN","result":"RECOVERED","captured_at_utc":(START+timedelta(seconds=7)).isoformat()})
        self.assertEqual(self.status.get()["channel_read_retries"],2)
        self.assertEqual([int((t-START).total_seconds()) for t,_ in self.calls],[0,2,7])
        self.assertEqual(set(MAPPING)-self.calls[1][1],{"electric",*FLAGS})
    def test_persistent_unknown_keeps_null_not_zero_and_next_minute(self):
        row=self.run_capture(lambda t:states(t,{"electric":"unknown"}),lambda t,n:states(t,{"electric":"unavailable"}))
        self.assertIsNone(row["electric"]);self.assertEqual(self.incident(row)["result"],"UNRESOLVED")
        self.assertEqual(len(self.calls),4)
        self.assertEqual(self.status.get()["missed_minutes"],0)
        self.spool.acknowledge(START)
        self.clock=START+timedelta(minutes=1)
        self.c.state_reader=lambda *_:states(self.clock)
        self.c.tick()
        self.assertEqual(self.spool.peek()[1]["electric"],1.2)
        self.assertEqual(self.status.get()["channel_read_retries"],0)
        self.assertEqual(self.status.get()["last_channel_read_incident"]["minute_utc"],START.isoformat())
    def test_actual_zero_is_valid_and_not_retried(self):
        row=self.run_capture(lambda t:states(t,{"electric":0}),lambda *_:self.fail("no retry"))
        self.assertEqual(row["electric"],0);self.assertEqual(len(self.calls),1)
    def test_retry_zero_is_valid(self):
        row=self.run_capture(lambda t:states(t,{"electric":"unavailable"}),lambda t,n:states(t,{"electric":0}))
        self.assertEqual(row["electric"],0);self.assertEqual(self.incident(row)["reason"],"UNAVAILABLE")
    def test_changed_operating_flags_prevent_mix(self):
        row=self.run_capture(lambda t:states(t,{"electric":"unknown"}),
            lambda t,n:states(t,{"electric":.5},{"threeway_valve_state":"Tank"}))
        self.assertIsNone(row["electric"]);self.assertEqual(self.incident(row)["result"],"MODE_UNCERTAIN")
    def test_missing_sensor_scoped_and_recovers(self):
        row=self.run_capture(lambda t:[r for r in states(t) if r["entity_id"]!=MAPPING["rh"]],lambda t,n:states(t))
        self.assertEqual(row["rh"],80);self.assertEqual(set(MAPPING)-self.calls[1][1],{"rh"})
        self.assertEqual(self.incident(row,"rh")["reason"],"MISSING")
    def test_sensor_scope_shrinks(self):
        row=self.run_capture(lambda t:states(t,{"electric":"unknown","rh":"unknown"}),
            lambda t,n:states(t,{"electric":.5,"rh":"unknown" if n==1 else 81}))
        self.assertEqual(row["rh"],81);self.assertEqual(row["electric"],.5)
        self.assertEqual(set(MAPPING)-self.calls[2][1],{"rh"})
    def test_bad_unit_unchanged(self):
        def wrong(t):
            r=states(t);next(s for s in r if s["entity_id"]==MAPPING["electric"])["attributes"]["unit_of_measurement"]="W";return r
        row=self.run_capture(wrong,lambda *_:self.fail("wrong unit is not retryable"))
        self.assertIsNone(row["electric"]);self.assertEqual(self.incident(row)["reason"],"UNIT_MISMATCH")
        self.assertEqual(len(self.calls),1)
    def test_retry_validation_not_bypassed(self):
        def wrong(t,n):
            r=states(t);next(s for s in r if s["entity_id"]==MAPPING["electric"])["attributes"]["unit_of_measurement"]="W";return r
        row=self.run_capture(lambda t:states(t,{"electric":"unknown"}),wrong)
        self.assertIsNone(row["electric"])
    def test_late_retry_preserves_original_snapshot(self):
        def late(t,n):
            self.clock+=timedelta(seconds=40)
            return states(self.clock,{"electric":.5})
        row=self.run_capture(lambda t:states(t,{"electric":"unknown"}),late,offset=12)
        self.assertIsNone(row["electric"]);self.assertEqual(row["captured_at_utc"],START+timedelta(seconds=12))
        self.assertEqual(row["heat"],4)
    def test_no_retry_after_last_start_budget(self):
        row=self.run_capture(lambda t:states(t,{"electric":"unknown"}),lambda *_:self.fail("late"),offset=34)
        self.assertIsNone(row["electric"]);self.assertEqual(len(self.calls),1)
    def test_transport_failure_on_optional_retry_retains_good_fields(self):
        def broken(*_):raise TimeoutError("private token")
        row=self.run_capture(lambda t:states(t,{"electric":"unknown"}),broken)
        self.assertEqual(row["heat"],4);self.assertIsNone(row["electric"])
        self.assertEqual(self.status.get()["missed_minutes"],0)
    def test_shared_temperature_not_requested(self):
        row=self.run_capture(lambda t:states(t,{"electric":"unknown"}),lambda t,n:states(t),
            opts=options(shared_temperature_from_utc=START.isoformat()))
        self.assertIsNone(row["room"]);self.assertIsNone(row["outdoor"])
        self.assertTrue({"room","outdoor"}<=self.calls[1][1])
        self.assertNotIn("room",json.loads(row["quality_json"])["issues"])
