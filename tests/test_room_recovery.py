"""Isolated synthetic tests of room-only history, never a user's HA/SQL."""
import threading
import unittest
from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import Mock,patch
from types import SimpleNamespace
import sys
from ems_gpt_hp.history_seed import LIVE_SOURCE,QUARTER_SOURCE,HOUR_SOURCE
from ems_gpt_hp.learning_app import Status,ResearchWorker
from ems_gpt_hp.learning_data import aggregate_slot
from ems_gpt_hp.learning_service import evaluate_learning
from ems_gpt_hp.learning_store import Store,DBConfig,ROOM_SOURCES,ROOM_BRIDGED_SOURCES,ROOM_HELD_SOURCE,merge_history,augment_room_history
from ems_gpt_hp.recorder_recovery import (RoomRecoveryWorker,RecorderReader,room_window_valid,recover_room_rows,STATS)
from test_learning_app import START,MAPPING,VALUES,minutes,options,states
from test_recorder_recovery import read_reply
from test_history_seed import fixture

H=timedelta(hours=1);Q=timedelta(minutes=15)
NOW=START+2*H;T=int(START.timestamp()*1000);DAY_MS=86400000
TARGET={"quarters":{START+i*Q for i in range(4)},"hour":True}
ENTITY=MAPPING["room"]

def sample(**changes):
    return dict(entity_id=ENTITY,period_minutes=15,period_start_utc=START,room_c=21.8,
                source=ROOM_SOURCES[15],imported_at_utc=NOW,**{})|changes

def recovered(events=None,data=None,target=TARGET):
    if data is None:data=fixture(12)[0]
    if events is None:events=[(T-7*3600000,21.8)]
    return recover_room_rows(data["five"],data["hour"],events,START,target,NOW,ENTITY)

class RoomRows(unittest.TestCase):
    def test_native_statistics_and_seven_hour_held(self):
        rows=recovered()
        self.assertEqual(len(rows),5)
        self.assertEqual([x["period_minutes"] for x in rows],[15,15,15,15,60])
        self.assertEqual(rows[0]["room_c"],VALUES["room"])
        self.assertEqual(rows[-1]["source"],ROOM_SOURCES[60])
    def test_incomplete_five_only_affected_quarter_and_hour(self):
        data=fixture(12)[0];data["five"]["room"]["rows"].pop(2)
        r=recovered(data=data)
        self.assertEqual(len(r),3);self.assertNotIn(START,[x["period_start_utc"] for x in r])
    def test_native_hour_required(self):
        data=fixture(12)[0];data["hour"]={}
        self.assertEqual(len(recovered(data=data)),4)
    def test_constant_state_without_native_statistics(self):
        r=recovered(data={"five":{},"hour":{}},events=[(T-3600000,21.8)])
        self.assertEqual(len(r),5)
        self.assertTrue(all(x["source"]==ROOM_HELD_SOURCE and x["room_c"]==21.8 for x in r))
    def test_partial_statistics_matching_held_state(self):
        data=fixture(12)[0];data["five"]["room"]["rows"].pop(2)
        r=recovered(data=data,events=[(T-300000,VALUES["room"])])
        self.assertEqual(len(r),5)
        self.assertEqual(r[0]["source"],ROOM_HELD_SOURCE)
        self.assertEqual(r[-1]["source"],ROOM_HELD_SOURCE)
    def test_missing_statistics_no_hold_across_change_or_invalid(self):
        for v in (None,22.0):
            r=recovered(data={"five":{},"hour":{}},events=[(T-300000,21.8),(T+1000,v),(T+2000,21.8)])
            self.assertEqual(len(r),3)
    def test_hour_hold_after_days_without_statistics(self):
        for days in (1,3,7,40):
            with self.subTest(days=days):
                r=recovered(data={"five":{},"hour":{}},events=[(T-days*DAY_MS,21.8)])
                self.assertEqual(len(r),5)
                self.assertTrue(all(x["source"]==ROOM_HELD_SOURCE and x["room_c"]==21.8 for x in r))

    def test_native_statistics_valid_after_days(self):
        r=recovered(events=[(T-7*DAY_MS,VALUES["room"])])
        self.assertEqual([x["source"] for x in r],[ROOM_SOURCES[15]]*4+[ROOM_SOURCES[60]])
    def test_native_data_remain_native(self):
        r=recovered(events=[(T-300000,VALUES["room"])])
        self.assertEqual([x["source"] for x in r],[ROOM_SOURCES[15]]*4+[ROOM_SOURCES[60]])
    def test_missing_invalid_or_future_at_start(self):
        for events in ([],[(T-7*DAY_MS,None)],[(T-5000,21.8),(T-1000,None)],[(T+1000,21.8)]):
            # A report after the start cannot fill the first interval backwards.
            self.assertNotIn(START,[r["period_start_utc"] for r in recovered(events)])
    def test_no_expiry_at_old_limit_or_during_interval(self):
        for age in (12*3600000,12*3600000+1,7*DAY_MS,40*DAY_MS):
            self.assertTrue(room_window_valid([(T-age,21.8)],T,T+900000))
        self.assertTrue(room_window_valid([(T-7*DAY_MS,21.8),(T+900000,None)],T,T+900000))
        self.assertFalse(room_window_valid([(T-7*DAY_MS,21.8),(T+899999,None)],T,T+900000))
        self.assertFalse(room_window_valid([(T-7*DAY_MS,1000)],T,T+900000))
    def test_invalid_midquarter_no_interpolation(self):
        events=[(T-1000,21.8),(T+1000,None),(T+2000,21.8)]
        r=recovered(events);self.assertEqual(len(r),3)
        self.assertFalse(any(x["period_start_utc"]==START for x in r))
    def test_recorder_boundary_proves_state_not_fresh_report(self):
        from urllib.parse import urlsplit,unquote
        for anchor in (START, START-timedelta(days=7)):
            with self.subTest(anchor=anchor):
                def reply(token,url,body=None):
                    if url==STATS:return read_reply(token,url,body)
                    self.assertTrue(unquote(urlsplit(url).path).endswith(START.isoformat()))
                    return [[dict(entity_id=ENTITY,state=str(VALUES["room"]),attributes={"unit_of_measurement":"°C"},
                        last_updated=anchor.isoformat())]]
                req=Mock(side_effect=reply);r=RecorderReader("t",MAPPING,request=req,state_reader=lambda *_:states(START))
                five,hourly,events=r.room_window(START)
                self.assertEqual(events,[(int(anchor.timestamp()*1000),VALUES["room"])])
                self.assertEqual(len(recover_room_rows(five,hourly,events,START,TARGET,NOW,ENTITY)),5)
                for call in req.call_args_list[:2]:self.assertEqual(call.args[2]["statistic_ids"],[ENTITY])
        ss=states(START);next(x for x in ss if x["entity_id"]==ENTITY)["attributes"]["unit_of_measurement"]="°F"
        self.assertEqual(RecorderReader("t",MAPPING,request=req,state_reader=lambda *_:ss).room_window(START),({},{},[]))

    def test_boundary_missing_or_invalid_is_not_replaced_by_later_state(self):
        for initial in (None,"unavailable","unknown","nan","1000"):
            with self.subTest(initial=initial):
                def reply(token,url,body=None):
                    if url==STATS:return read_reply(token,url,body)
                    def record(t,v):
                        return dict(entity_id=ENTITY,state=v,attributes={"unit_of_measurement":"°C"},
                                    last_updated=t.isoformat())
                    seq=[] if initial is None else [record(START,initial)]
                    return [seq+[record(START+Q,str(VALUES["room"]))]]
                five,hourly,events=RecorderReader("t",MAPPING,request=reply,state_reader=lambda *_:states(START)).room_window(START)
                rows=recover_room_rows(five,hourly,events,START,TARGET,NOW,ENTITY)
                self.assertEqual(len(rows),3)
                self.assertNotIn(START,[r["period_start_utc"] for r in rows])

    def test_partial_statistics_conflict_not_overridden_by_held_state(self):
        data=fixture(12)[0];data["five"]["room"]["rows"].pop(2)
        r=recovered(data=data,events=[(T-7*DAY_MS,VALUES["room"]+1)])
        self.assertEqual(len(r),3)
        self.assertNotIn(START,[row["period_start_utc"] for row in r])

    def test_real_history_invalid_preserved(self):
        def reply(token,url,body=None):
            if url==STATS:return read_reply(token,url,body)
            return [[dict(entity_id=ENTITY,state=v,attributes={"unit_of_measurement":"°C"},last_updated=t.isoformat())
                     for t,v in ((START-H,"21.8"),(START+timedelta(minutes=5),"unavailable"),
                                 (START+timedelta(minutes=7),"21.8"))]]
        five,hourly,events=RecorderReader("t",MAPPING,request=reply,state_reader=lambda *_:states(START)).room_window(START)
        self.assertEqual(events[1][1],"unavailable")
        self.assertEqual(len(recover_room_rows(five,hourly,events,START,TARGET,NOW,ENTITY)),3)
    def test_future_and_misaligned_rejected(self):
        data=fixture(12)[0]
        with self.assertRaises(ValueError):recover_room_rows(data["five"],data["hour"],[],START,TARGET,START,ENTITY)
        data["hour"]["room"]["rows"][0][0]+=1
        with self.assertRaises(ValueError):recovered(data=data)

class RoomMerge(unittest.TestCase):
    def test_only_temperature_merged_into_complete_live_row(self):
        live=aggregate_slot(minutes(),START);live["room"]=None
        before=dict(live)
        merged=merge_history([live],[],"slot_start_utc")
        result=augment_room_history(merged,[live],[],[sample()],"slot_start_utc")[0]
        self.assertEqual(result["room"],21.8);self.assertEqual(result["room_source"],ROOM_SOURCES[15])
        self.assertEqual(result["source"],LIVE_SOURCE)
        self.assertEqual(live,before)
        self.assertEqual({k:v for k,v in result.items() if k not in ("room","room_source","source")},
                         {k:v for k,v in before.items() if k!="room"})
        report,rows=evaluate_learning([result],START+Q,40)
        self.assertEqual(rows[0].room,21.8);self.assertEqual(report["room_history_counts"],{ROOM_SOURCES[15]:1})
    def test_valid_live_wins_and_seed_fallback_only_for_room(self):
        live=aggregate_slot(minutes(),START);seed=dict(live,room=17,source=QUARTER_SOURCE)
        r=augment_room_history(merge_history([live],[seed],"slot_start_utc"),[live],[seed],[sample()],"slot_start_utc")[0]
        self.assertEqual(r["room"],live["room"]);self.assertEqual(r["room_source"],LIVE_SOURCE)
        live["room"]=None
        r=augment_room_history(merge_history([live],[seed],"slot_start_utc"),[live],[seed],[sample()],"slot_start_utc")[0]
        self.assertEqual(r["room"],17);self.assertEqual(r["room_source"],QUARTER_SOURCE)
    def test_hourly_fills_room_without_touching_energy_and_no_fake_row(self):
        row={"hour_start_utc":START,"room_c":None,"co_electric_kwh":3,"outdoor_c":4,"source":LIVE_SOURCE}
        r=augment_room_history([row],[row],[],[sample(period_minutes=60,source=ROOM_SOURCES[60])],"hour_start_utc")[0]
        self.assertEqual(r["room_c"],21.8);self.assertEqual(r["co_electric_kwh"],3)
        self.assertEqual(augment_room_history([],[],[],[sample()],"slot_start_utc"),[])

class RoomSQL(unittest.TestCase):
    def setUp(self):
        self.store=Store(DBConfig("localhost",3306,"ems_gpt","hp","test",False),ENTITY)
        self.cur=Mock();self.cur.rowcount=1;self.conn=Mock()
        self.conn.cursor.return_value=nullcontext(self.cur);self.store.connection=lambda:nullcontext(self.conn)
    def test_missing_room_targets_independent_of_co_and_existing_seed_null(self):
        self.cur.fetchall.side_effect=[[],[{"slot_start_utc":START,"room":None},{"slot_start_utc":START+Q,"room":21}],
            [{"slot_start_utc":START,"room":None},{"slot_start_utc":START+2*Q,"room":21}],[],[],[]]
        r=self.store.room_recovery_targets(START,START+H)
        self.assertEqual(r,{START:{"quarters":{START,START+3*Q},"hour":True}})
    def test_append_only_duplicate_and_invalid_entity(self):
        integrity=type("IntegrityError",(Exception,),{})
        with patch.dict(sys.modules,{"pymysql":SimpleNamespace(err=SimpleNamespace(IntegrityError=integrity))}):
            self.assertEqual(self.store.insert_room_history([sample()]),{"quarters":1,"hours":0})
            sql=self.cur.execute.call_args.args[0]
            self.assertTrue(sql.startswith("INSERT INTO ems_gpt_hp_room_history"));self.assertNotIn("UPDATE",sql)
            self.cur.execute.side_effect=integrity(1062,"duplicate")
            self.assertEqual(self.store.insert_room_history([sample(room_c=24)]),{"quarters":0,"hours":0})
            for bad in (sample(entity_id="sensor.other"),sample(room_c=float("nan")),sample(period_minutes=5),
                        sample(period_start_utc=START+timedelta(minutes=1)),sample(imported_at_utc=START)):
                with self.assertRaises(ValueError):self.store.insert_room_history([bad])
    def test_optional_schema_failure_but_transport_not_hidden(self):
        self.cur.execute.side_effect=Exception(1146,"missing")
        self.assertIsNone(self.store._room_history(self.cur,START,NOW,15))
        with self.assertRaises(Exception):self.store._room_history(self.cur,START,NOW,15,strict=True)
        self.cur.execute.side_effect=Exception(2013,"lost")
        with self.assertRaises(Exception):self.store._room_history(self.cur,START,NOW,15)
    def test_coverage_counts_unique_live_and_recovery(self):
        self.cur.fetchall.side_effect=[[{"slot_start_utc":START,"room":21}],
                [{"slot_start_utc":START,"room":22},{"slot_start_utc":START+Q,"room":22}],
                [{"period_start_utc":START+2*Q,"room_c":21.8,"source":ROOM_SOURCES[15]}]]
        c=self.store._room_coverage(self.cur,NOW)
        self.assertEqual((c["live_quarters"],c["recorder_quarters"],c["missing_quarters"]),(1,2,93))

class RoomScheduler(unittest.TestCase):
    def setUp(self):
        self.s=Status();self.s.update(database="CONNECTED",finalized_minute_utc=(NOW-timedelta(minutes=1)).isoformat())
        self.store=Mock();self.store.room_recovery_targets.return_value={START:TARGET}
        self.store.insert_room_history.return_value={"quarters":4,"hours":1}
        self.r=Mock();d=fixture(12)[0];self.r.room_window.return_value=(d["five"],d["hour"],[(T-3600000,21.8)])
        self.clock=[NOW];self.stop=threading.Event()
    def worker(self,opts=None):return RoomRecoveryWorker(opts or options(),self.store,self.s,self.stop,reader=self.r,clock=lambda:self.clock[0])
    def test_recovery_independent_and_interval(self):
        w=self.worker();w.tick();w.tick()
        self.assertEqual(self.s.get()["room_recovery_imported"],{"quarters":4,"hours":1})
        self.assertEqual(self.s.get()["room_recovery"],"IDLE");self.r.room_window.assert_called_once()
        start,end=self.store.room_recovery_targets.call_args.args
        self.assertEqual(end-start,timedelta(hours=24))
        self.assertEqual(self.s.get()["recovery"],"WAITING")
    def test_disabled_and_missing_schema_fail_soft(self):
        self.worker(options(recorder_recovery_enabled=False)).tick()
        self.store.room_recovery_targets.assert_not_called()
        self.store.room_recovery_targets.side_effect=Exception(1146,"missing")
        self.worker().tick();self.assertEqual(self.s.get()["room_recovery_error_code"],"ROOM_SCHEMA_OR_PERMISSION")
        self.assertEqual(self.s.get()["database"],"CONNECTED")
    def test_empty_and_retry_without_false_recovery(self):
        self.r.room_window.return_value=({}, {}, [])
        self.worker().tick()
        self.assertEqual(self.s.get()["room_recovery"],"GAPS_REMAIN")
        self.assertEqual(self.s.get()["room_recovery_unrecoverable"],5)
        self.store.insert_room_history.assert_not_called()

class ShortGapRecovery(unittest.TestCase):
    def evidence(self):
        d=fixture(12)[0]
        d["five"]["room"]["bounds"]={r[0]:(r[2],r[2],r[2]) for r in d["five"]["room"]["rows"]}
        return d
    def test_short_gap_recovered_with_native_quarter_and_hour(self):
        v=VALUES["room"];d=self.evidence()
        events=[(T-7*DAY_MS,v),(T+3*900000+588000,"unavailable"),(T+3*900000+652000,v)]
        r=recovered(events,d)
        self.assertEqual(len(r),5)
        self.assertEqual(r[3]["source"],ROOM_BRIDGED_SOURCES[15])
        self.assertEqual(r[3]["room_c"],v)
        self.assertEqual(r[4]["source"],ROOM_BRIDGED_SOURCES[60])
    def test_not_recovered_without_complete_matching_extrema(self):
        v=VALUES["room"]
        for reason in ("missing","changed","spread","long","open","invalid","initial","combined"):
            with self.subTest(reason=reason):
                d=self.evidence();e=[(T-1000,v),(T+1000,"unavailable"),(T+65000,v)]
                if reason=="missing":d["five"]["room"]["bounds"].pop(T)
                if reason=="changed":e[-1]=(T+65000,v+.1)
                if reason=="spread":d["five"]["room"]["bounds"][T]=(v,v-.1,v+.1)
                if reason=="long":e[-1]=(T+121001,v)
                if reason=="open":e.pop()
                if reason=="invalid":e[1]=(T+1000,None)
                if reason=="initial":e.pop(0)
                if reason=="combined":e.extend([(T+200000,"unknown"),(T+260001,v)])
                self.assertNotIn(START,[r["period_start_utc"] for r in recovered(e,d) if r["period_minutes"]==15])
    def test_source_persisted_insert_only(self):
        test=RoomSQL();test.setUp()
        integrity=type("IntegrityError",(Exception,),{})
        with patch.dict(sys.modules,{"pymysql":SimpleNamespace(err=SimpleNamespace(IntegrityError=integrity))}):
            self.assertEqual(test.store.insert_room_history([sample(source=ROOM_BRIDGED_SOURCES[15])]),{"quarters":1,"hours":0})
            self.assertIn(ROOM_BRIDGED_SOURCES[15],test.cur.execute.call_args.args[1])

    def test_reader_requests_extrema_and_preserves_only_explicit_status(self):
        value=VALUES["room"]
        def reply(token,url,body=None):
            if url==STATS:
                response=read_reply(token,url,body)
                if body["period"]=="5minute":
                    self.assertEqual(body["types"],["mean","min","max"])
                    for row in response["service_response"]["statistics"][ENTITY]:
                        row.update(min=value,max=value)
                return response
            return [[dict(entity_id=ENTITY,state=str(v),attributes={"unit_of_measurement":"°C"},
                last_updated=(START+timedelta(seconds=t)).isoformat()) for t,v in ((0,value),(20,"unavailable"),(84,value))]]
        five,hourly,events=RecorderReader("t",MAPPING,request=reply,state_reader=lambda *_:states(START)).room_window(START)
        self.assertEqual(events[1][1],"unavailable")
        rows=recover_room_rows(five,hourly,events,START,TARGET,NOW,ENTITY)
        self.assertEqual(rows[0]["source"],ROOM_BRIDGED_SOURCES[15])
