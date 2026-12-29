import sys
import threading
import unittest
from contextlib import nullcontext
from datetime import timedelta,datetime
from types import SimpleNamespace
from unittest.mock import Mock,patch
from ems_gpt_hp.recorder_recovery import (RecorderReader, RecoveryWorker, recover_rows, STATS,
                                         MAX_HOURS, request_json, room_window_valid, held_room_value)
from ems_gpt_hp.learning_app import Status
from ems_gpt_hp.learning_store import Store,DBConfig,RecoverySchemaMissing,merge_history
from ems_gpt_hp.learning_data import aggregate_slot
from ems_gpt_hp.history_seed import QUARTER_SOURCE,HOUR_SOURCE
from test_history_seed import fixture
from test_learning_app import START, MAPPING, VALUES, FVALUES, states, options, minutes

H=timedelta(hours=1)
Q=timedelta(minutes=15)
TARGET={"quarters":{START+i*Q for i in range(4)},"hour":True}
NOW=START+2*H

def read_reply(token,url,body=None):
    if url==STATS:
        step=timedelta(minutes=5) if body["period"]=="5minute" else H
        start=datetime.fromisoformat(body["start_time"]);end=datetime.fromisoformat(body["end_time"])
        out={}
        for eid in body["statistic_ids"]:
            k=next(k for k,v in MAPPING.items() if v==eid)
            out[eid]=[dict(start=(start+i*step).isoformat(),end=(start+(i+1)*step).isoformat(),
                           mean=VALUES[k]) for i in range((end-start)//step)]
        return {"changed_states":[],"service_response":{"statistics":out}}
    assert "/history/period/" in url and body is None
    return [[dict(entity_id=MAPPING[k],state=v,last_updated=START.isoformat())] for k,v in FVALUES.items()]

def reader(request=read_reply):
    return RecorderReader("test",MAPPING,request=request,state_reader=lambda *_:states(START))

class RecoveryRows(unittest.TestCase):
    def test_unchanged_room_state_is_valid_for_days_but_invalid_states_break_it(self):
        start_ms=int(START.timestamp()*1000)
        old=[(start_ms-3*24*3600*1000,21.0)]
        self.assertTrue(room_window_valid(old,start_ms,start_ms+3600000))
        self.assertEqual(held_room_value(old,start_ms,start_ms+3600000),21.0)
        interrupted=old+[(start_ms+1800000,None)]
        self.assertFalse(room_window_valid(interrupted,start_ms,start_ms+3600000))
        self.assertIsNone(held_room_value(interrupted,start_ms,start_ms+3600000))

    def test_room_reader_uses_requested_start_as_held_state_boundary(self):
        def request_room(token,url,body=None):
            if url==STATS:return read_reply(token,url,body)
            return [[dict(entity_id=MAPPING["room"],state="21",
                          attributes={"unit_of_measurement":"°C"},
                          last_updated=START.isoformat())]]
        room_reader=RecorderReader("test",MAPPING,request=request_room,state_reader=lambda *_:states(START))
        five,hourly,events=room_reader.room_window(START)
        self.assertTrue(events)
        self.assertEqual(events[0][0],int(START.timestamp()*1000))
        self.assertEqual(events[0][1],21.0)

    def test_native_service_contract_and_whitelist(self):
        req=Mock(side_effect=read_reply)
        d,e=reader(req).window(START)
        q,h=recover_rows(d,e,START,TARGET,NOW)
        self.assertEqual((len(q),len(h)),(4,1))
        self.assertEqual(q[0]["source"],QUARTER_SOURCE)
        self.assertEqual(h[0]["source"],HOUR_SOURCE)
        self.assertEqual(h[0]["co_electric_kwh"],1.2)
        self.assertEqual(q[0]["dhw"],0)
        self.assertNotIn("sample_count",q[0])
        calls=req.call_args_list
        self.assertEqual(len(calls),5)
        for a in calls[:-1]:
            body=a.args[2];self.assertEqual(a.args[1],STATS)
            self.assertEqual(body["types"],["mean"]);self.assertEqual(set(body["statistic_ids"])<=set(MAPPING.values()),True)
            if MAPPING["electric"] in body["statistic_ids"]:self.assertEqual(body["units"],{"power":"kW"})
        self.assertIn("/history/period/",calls[-1].args[1])
    def test_only_read_endpoints_and_no_redirects(self):
        for url,body in [("http://supervisor/core/api/services/switch/turn_on",{}),
                         ("http://example.test/core/api/history/period/test?filter_entity_id=x&end_time=x",None),
                         (STATS,None),("http://supervisor/core/api/states/switch.hp",{})]:
            with patch("urllib.request.build_opener") as opener:
                with self.assertRaises(ValueError):request_json("test",url,body)
                opener.assert_not_called()
        from ems_gpt_hp.learning_data import NoRedirect
        with self.assertRaises(ValueError):NoRedirect().redirect_request(None,None,None,None,None)
    def test_partial_numeric_only_affected_quarter_and_hour(self):
        d,e=fixture(12);d["five"]["electric"]["rows"].pop(1)
        q,h=recover_rows(d,e,START,TARGET,NOW)
        self.assertEqual(len(q),3);self.assertEqual(h,[])
        self.assertNotIn(START,[r["slot_start_utc"] for r in q])
    def test_missing_optional_channel_does_not_discard_hp(self):
        d,e=fixture(12);d["five"]["room"]["rows"].pop()
        q,h=recover_rows(d,e,START,TARGET,NOW)
        self.assertEqual((len(q),len(h)),(4,1))
        self.assertIsNone(q[-1]["room"]);self.assertIsNone(h[0]["room_c"])
    def test_no_flag_initial_and_unknown_midwindow(self):
        d,e=fixture(12);e["defrosting_state"][0][0]+=300000
        q,h=recover_rows(d,e,START,TARGET,NOW)
        self.assertEqual(len(q),3);self.assertEqual(len(h),1)
        e["force_heater_state"].append([int((START+2*Q).timestamp()*1000),"unavailable"])
        q,h=recover_rows(d,e,START,TARGET,NOW);self.assertEqual(len(q),1)
    def test_actual_zero_and_no_future(self):
        d,e=fixture(12)
        for k in ("heat","electric","freq"):
            for kind in ("five","hour"):
                for r in d[kind][k]["rows"]:r[2]=0
        q,h=recover_rows(d,e,START,TARGET,NOW)
        self.assertEqual(q[0]["mode"],"IDLE");self.assertEqual(h[0]["co_electric_kwh"],0)
        with self.assertRaises(ValueError):recover_rows(d,e,START,TARGET,START)
    def test_duplicate_bad_timestamp_rejected(self):
        def bad(*a):
            r=read_reply(*a)
            if a[1]==STATS:
                rows=next(iter(r["service_response"]["statistics"].values()));rows.append(rows[0])
            return r
        with self.assertRaises(ValueError):reader(bad).window(START)
    def test_wrong_current_unit_never_assumed(self):
        ss=states(START)
        next(s for s in ss if s["entity_id"]==MAPPING["electric"])["attributes"]["unit_of_measurement"]="W"
        d,e=RecorderReader("test",MAPPING,request=read_reply,state_reader=lambda *_:ss).window(START)
        self.assertNotIn("electric",d["five"])
        self.assertEqual(recover_rows(d,e,START,TARGET,NOW),([],[]))
    def test_recovered_row_replaces_partial_seed_but_not_reliable_live(self):
        q,h=recover_rows(*fixture(12),START,TARGET,NOW)
        partial=dict(q[0],electric=None,mode="UNKNOWN")
        merged=merge_history([], [partial], "slot_start_utc", q)
        self.assertEqual(merged[0]["source"],QUARTER_SOURCE)
        self.assertEqual(merged[0]["electric"],q[0]["electric"])
        live=aggregate_slot(minutes(),START)
        merged=merge_history([live], [partial], "slot_start_utc", q)
        self.assertEqual(merged[0]["source"],"HA_MINUTE_SNAPSHOT")
        live["electric"]=None
        merged=merge_history([live], [partial], "slot_start_utc", q)
        self.assertEqual(merged[0]["source"],QUARTER_SOURCE)

class Scheduler(unittest.TestCase):
    def setUp(self):
        self.s=Status();self.stop=threading.Event();self.clock=[NOW]
        self.s.update(database="CONNECTED",finalized_minute_utc=(NOW-timedelta(minutes=1)).isoformat())
        self.store=Mock();self.store.recovery_targets.return_value={START:TARGET}
        self.store.insert_recovered_history.return_value={"quarters":4,"hours":1}
        self.r=Mock();self.r.window.return_value=fixture(12)
        self.worker=self.make()
    def make(self,opts=None):
        return RecoveryWorker(opts or options(),self.store,self.s,self.stop,reader=self.r,clock=lambda:self.clock[0])
    def test_first_run_and_interval(self):
        self.worker.tick()
        self.assertEqual(self.s.get()["recovery_imported"],{"quarters":4,"hours":1})
        self.assertEqual(self.s.get()["recovery"],"IDLE")
        self.worker.tick();self.assertEqual(self.r.window.call_count,1)
        self.clock[0]+=Q;self.store.recovery_targets.return_value={}
        self.worker.tick();self.assertEqual(self.r.window.call_count,1)
    def test_default_24_hour_window_and_configurable_bounds(self):
        self.worker.tick()
        start,end=self.store.recovery_targets.call_args.args
        self.assertEqual(start,NOW-timedelta(hours=24))
        self.assertEqual(end,NOW-H)
        self.assertEqual(self.s.get()["recovery_lookback_hours"],24)
        for hours in (12,48,168):
            self.make(options(recorder_recovery_hours=hours)).tick()
            self.assertEqual(self.store.recovery_targets.call_args.args[0],NOW-timedelta(hours=hours))
        for bad in (11,169,True,"24"):
            with self.assertRaises(ValueError):options(recorder_recovery_hours=bad)
    def test_waits_until_db_and_watermark(self):
        self.s.update(database="WAITING_SCHEMA")
        self.worker.tick();self.store.recovery_targets.assert_not_called()
        self.s.update(database="CONNECTED",finalized_minute_utc=None)
        self.worker.tick();self.store.recovery_targets.assert_not_called()
        self.s.update(finalized_minute_utc=(START+H-timedelta(minutes=1)).isoformat())
        self.worker.tick();self.assertEqual(self.store.recovery_targets.call_args.args[1],START+H)
    def test_restart_no_duplicates_when_seed_present(self):
        self.worker.tick();self.store.recovery_targets.return_value={}
        self.make().tick();self.assertEqual(self.store.insert_recovered_history.call_count,1)
    def test_error_independent_and_retry(self):
        self.r.window.side_effect=TimeoutError("secret")
        self.worker.tick()
        self.assertEqual(self.s.get()["recovery_error_code"],"RECORDER_READ_FAILED")
        self.assertEqual(self.s.get()["database"],"CONNECTED")
        self.clock[0]+=Q;self.r.window.side_effect=None
        self.worker.tick();self.assertEqual(self.s.get()["recovery"],"IDLE")
    def test_missing_recovery_schema_has_actionable_status(self):
        self.store.recovery_targets.side_effect=RecoverySchemaMissing("missing recovery tables")
        self.worker.tick()
        self.assertEqual(self.s.get()["recovery"],"ERROR")
        self.assertEqual(self.s.get()["recovery_error_code"],"RECOVERY_SCHEMA_REQUIRED")
        self.r.window.assert_not_called()
        self.store.insert_recovered_history.assert_not_called()
    def test_sql_failure_no_false_counts(self):
        self.store.insert_recovered_history.side_effect=RuntimeError("lock")
        self.worker.tick()
        self.assertEqual(self.s.get()["recovery_error_code"],"SQL_HISTORY_WRITE_FAILED")
        self.assertEqual(self.s.get()["recovery_imported"],{"quarters":0,"hours":0})
    def test_disabled_no_access(self):
        self.make(options(recorder_recovery_enabled=False)).tick()
        self.assertEqual(self.s.get()["recovery"],"DISABLED")
        self.r.window.assert_not_called();self.store.recovery_targets.assert_not_called()
    def test_bounded_rotation(self):
        self.store.recovery_targets.return_value={START-i*H:{"quarters":set(),"hour":True} for i in range(10)}
        self.r.window.return_value=({"five":{},"hour":{}},{})
        self.worker.tick()
        self.assertEqual(self.r.window.call_count,MAX_HOURS)
        self.clock[0]+=Q;self.worker.tick()
        self.assertEqual(len({c.args[0] for c in self.r.window.call_args_list}),10)

class SQL(unittest.TestCase):
    def setUp(self):
        self.store=Store(DBConfig("localhost",3306,"ems_gpt","hp","test",False))
        self.conn=Mock();self.cur=Mock();self.cur.rowcount=1
        self.conn.cursor.return_value=nullcontext(self.cur)
        self.store.connection=lambda:nullcontext(self.conn)
        self.q,self.h=recover_rows(*fixture(12),START,TARGET,NOW)
        self.integrity=type("IntegrityError",(Exception,),{})
        self.driver=SimpleNamespace(err=SimpleNamespace(IntegrityError=self.integrity))
    def test_insert_only_and_duplicate(self):
        with patch.dict(sys.modules,{"pymysql":self.driver}):
            self.assertEqual(self.store.insert_recovered_history(self.q,self.h),{"quarters":4,"hours":1})
            for call in self.cur.execute.call_args_list:
                sql=call.args[0]
                self.assertTrue(sql.startswith(("INSERT INTO ems_gpt_hp_history_15_recovery","INSERT INTO ems_gpt_hp_history_hourly_recovery")))
                self.assertNotIn("UPDATE",sql);self.assertNotIn("IGNORE",sql)
            self.cur.execute.side_effect=self.integrity(1062,"duplicate")
            self.assertEqual(self.store.insert_recovered_history(self.q,self.h),{"quarters":0,"hours":0})
            self.cur.execute.side_effect=self.integrity(1048,"null")
            with self.assertRaises(self.integrity):self.store.insert_recovered_history(self.q,self.h)
    def test_targets_recover_partial_seed_and_skip_complete_seed_or_live(self):
        from ems_gpt_hp.learning_data import HP_CHANNELS
        partial_quarter={"slot_start_utc":START+Q}
        complete_quarter={"slot_start_utc":START+2*Q,"mode":"HEAT",
                          **{k:1.0 for k in HP_CHANNELS}}
        complete_hour={"hour_start_utc":START,"co_electric_kwh":1.0,"outdoor_c":4.0}
        self.cur.fetchall.side_effect=[
            [aggregate_slot(minutes(),START)],
            [partial_quarter,complete_quarter],
            [],
            [],
            [complete_hour],
            [],
        ]
        targets=self.store.recovery_targets(START,START+H)
        self.assertEqual(targets,{START:{"quarters":{START+Q,START+3*Q},"hour":False}})
    def test_missing_recovery_table_is_classified(self):
        def missing_sidecar(sql,*args):
            if "history_15_recovery" in sql:
                raise Exception(1146,"missing table")
        self.cur.fetchall.return_value=[]
        self.cur.execute.side_effect=missing_sidecar
        with self.assertRaises(RecoverySchemaMissing):self.store.recovery_targets(START,START+H)
    def test_permission_failure_not_swallowed(self):
        self.cur.execute.side_effect=Exception(1142,"denied")
        with self.assertRaises(Exception):self.store.recovery_targets(START,START+H)
