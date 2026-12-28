"""Synthetic historical communication gaps. No production telemetry."""
from copy import deepcopy
from datetime import timedelta
import unittest
from ems_gpt_hp.recorder_recovery import recover_rows, RecorderReader, MAX_FLAG_GAP_MS
from ems_gpt_hp.history_seed import QUARTER_SOURCE, FLAG_BRIDGED_SOURCE, QUARTER_SOURCES, HOUR_SOURCE
from ems_gpt_hp.learning_service import evaluate_learning,evaluate_quarterly
from ems_gpt_hp.learning_store import merge_history,augment_room_history
from ems_gpt_hp.learning_data import aggregate_slot
from ems_gpt_hp.telemetry import EVENT_KEYS
from test_history_seed import fixture
from test_learning_app import START, FVALUES, minutes
from test_recorder_recovery import reader, read_reply, TARGET, NOW

A=int(START.timestamp()*1000)
Q=timedelta(minutes=15)
QMS=900000
FLAG=EVENT_KEYS[0]

def interval(events,key,offset=420000,duration=800,after=None,unknown="unknown"):
    events[key].extend([[A+offset,unknown],[A+offset+duration,FVALUES[key] if after is None else after]])

def rows(data,events,targets=TARGET):
    q,h=recover_rows(data,events,START,targets,NOW)
    return {r["slot_start_utc"]:r for r in q},h

class FlagBridge(unittest.TestCase):
    def test_six_simultaneous_temporary_unknown_values(self):
        d,e=fixture(12)
        for i,k in enumerate(EVENT_KEYS):
            interval(e,k,offset=420000+i*10,duration=800)
        copy=deepcopy((d,e))
        q,h=rows(d,e)
        self.assertEqual(len(q),4);self.assertEqual(len(h),1)
        self.assertEqual(q[START]["source"],FLAG_BRIDGED_SOURCE)
        self.assertEqual(q[START]["mode"],"HEAT")
        self.assertTrue(all(q[START+i*Q]["source"]==QUARTER_SOURCE for i in range(1,4)))
        self.assertEqual((d,e),copy)
        q0,_=rows(*fixture(12))
        self.assertEqual({k:v for k,v in q[START].items() if k not in ("source","room")},{k:v for k,v in q0[START].items() if k not in ("source","room")})
        self.assertIsNone(q[START]["room"])
        self.assertEqual(h[0]["source"],HOUR_SOURCE)

    def test_boundary_inclusive_and_above_limit(self):
        for ms in (1,MAX_FLAG_GAP_MS,MAX_FLAG_GAP_MS+1,60000):
            with self.subTest(ms=ms):
                d,e=fixture(12);interval(e,FLAG,duration=ms)
                q,_=rows(d,e)
                if ms<=MAX_FLAG_GAP_MS:self.assertEqual(q[START]["source"],FLAG_BRIDGED_SOURCE)
                else:self.assertNotIn(START,q)

    def test_changed_return_state_rejected(self):
        d,e=fixture(12);interval(e,FLAG,after="on")
        q,_=rows(d,e)
        self.assertNotIn(START,q)

    def test_unavailable_not_treated_as_unknown(self):
        d,e=fixture(12);interval(e,FLAG,unknown="unavailable")
        self.assertNotIn(START,rows(d,e)[0])

    def test_invalid_prior_rejected(self):
        d,e=fixture(12);e[FLAG]=[[A,"unavailable"]];interval(e,FLAG)
        self.assertNotIn(START,rows(d,e)[0])

    def test_no_return_state_rejected(self):
        d,e=fixture(12);e[FLAG].append([A+420000,"unknown"])
        self.assertNotIn(START,rows(d,e)[0])

    def test_unknown_initial_state_rejected(self):
        d,e=fixture(12);e[FLAG]=[[A,"unknown"],[A+800,"off"]]
        self.assertNotIn(START,rows(d,e)[0])

    def test_missing_native_power_or_required_other_channel_rejected(self):
        for k in ("electric","heat","inlet","cool"):
            with self.subTest(k=k):
                d,e=fixture(12);interval(e,FLAG);d["five"][k]["rows"].pop(1)
                self.assertNotIn(START,rows(d,e)[0])

    def test_incomplete_room_still_recoverable_independently(self):
        d,e=fixture(12);interval(e,FLAG);d["five"]["room"]["rows"].pop(1)
        q,_=rows(d,e)
        self.assertEqual(q[START]["source"],FLAG_BRIDGED_SOURCE)
        self.assertIsNone(q[START]["room"])

    def test_real_transition_in_other_flag_rejected_for_bridging(self):
        d,e=fixture(12);interval(e,FLAG)
        e["threeway_valve_state"].append([A+500000,"TANK"])
        self.assertNotIn(START,rows(d,e)[0])

    def test_actual_defrost_or_aux_not_mislabeled_as_heating(self):
        for k,mode in ((FLAG,"DEFROST"),("internal_heater_state","AUX")):
            with self.subTest(k=k):
                d,e=fixture(12);e[k]=[[A,"on"]];interval(e,k,after="on")
                q,_=rows(d,e)
                self.assertEqual(q[START]["mode"],mode)
                self.assertEqual(q[START]["source"],FLAG_BRIDGED_SOURCE)

    def test_repeated_unknown_reports_same_run(self):
        d,e=fixture(12)
        e[FLAG].extend([[A+420000,"unknown"],[A+421000,"unknown"],[A+423000,"off"]])
        self.assertEqual(rows(d,e)[0][START]["source"],FLAG_BRIDGED_SOURCE)

    def test_multiple_separate_gaps_total_over_limit_rejected(self):
        d,e=fixture(12);interval(e,FLAG,offset=420000,duration=3000);interval(e,FLAG,offset=430000,duration=3000)
        self.assertNotIn(START,rows(d,e)[0])

    def test_multiple_overlapping_channel_gaps_union_not_sum(self):
        d,e=fixture(12)
        interval(e,EVENT_KEYS[0],offset=420000,duration=3000)
        interval(e,EVENT_KEYS[1],offset=422000,duration=3000)
        self.assertEqual(rows(d,e)[0][START]["source"],FLAG_BRIDGED_SOURCE)

    def test_multiple_nonoverlapping_flags_total_over_limit(self):
        d,e=fixture(12)
        interval(e,EVENT_KEYS[0],offset=420000,duration=3000)
        interval(e,EVENT_KEYS[1],offset=424000,duration=3000)
        self.assertNotIn(START,rows(d,e)[0])

    def test_cross_quarter_unknown_not_repaired(self):
        d,e=fixture(12);interval(e,FLAG,offset=QMS-200,duration=800)
        q,_=rows(d,e)
        self.assertNotIn(START,q);self.assertNotIn(START+Q,q)
        self.assertEqual(len(q),2)

    def test_unknown_before_hour_boundary_not_backfilled(self):
        d,e=fixture(12);e[FLAG]=[[A,"unknown"],[A+400,"off"]]
        self.assertNotIn(START,rows(d,e)[0])

    def test_unknown_at_end_no_evidence_within_window(self):
        d,e=fixture(12);e[FLAG].append([A+4*QMS-500,"unknown"])
        self.assertNotIn(START+3*Q,rows(d,e)[0])

    def test_targeted_recovery_only(self):
        d,e=fixture(12);interval(e,FLAG)
        q,h=rows(d,e,{"quarters":{START+Q},"hour":False})
        self.assertEqual(set(q),{START+Q});self.assertEqual(q[START+Q]["source"],QUARTER_SOURCE);self.assertFalse(h)

    def test_reader_preserves_short_unknown_events_and_recovery(self):
        def reply(token,url,body=None):
            data=read_reply(token,url,body)
            if body is None:
                for seq in data:
                    initial=seq[0]
                    seq.extend([dict(initial,state="unknown",last_updated=(START+timedelta(minutes=7)).isoformat()),
                                dict(initial,last_updated=(START+timedelta(minutes=7,milliseconds=800)).isoformat())])
            return data
        d,e=reader(reply).window(START)
        self.assertEqual(rows(d,e)[0][START]["source"],FLAG_BRIDGED_SOURCE)

    def test_learning_and_forecast_keep_source(self):
        d,e=fixture(12);interval(e,FLAG)
        q,_=rows(d,e);r,_=evaluate_learning([q[START]],START+Q,40)
        self.assertEqual(r["flag_bridged_quarters"],1)
        self.assertEqual(r["history_counts"],{FLAG_BRIDGED_SOURCE:1})
        self.assertEqual(r["data_origin"],QUARTER_SOURCE)
        self.assertEqual(evaluate_quarterly([q[START]],START+Q)["source"],"PAST_MEASUREMENTS_WITH_HA_RECORDER")
        self.assertIn(FLAG_BRIDGED_SOURCE,QUARTER_SOURCES)

    def test_live_preferred_and_temperature_provenance(self):
        d,e=fixture(12);interval(e,FLAG)
        q,_=rows(d,e);live=aggregate_slot(minutes(),START)
        self.assertEqual(merge_history([live],[q[START]],"slot_start_utc")[0]["source"],"HA_MINUTE_SNAPSHOT")
        live["electric"]=None
        merged=merge_history([live],[q[START]],"slot_start_utc")
        self.assertEqual(merged[0]["source"],FLAG_BRIDGED_SOURCE)
        a=augment_room_history(merged,[live],[q[START]],[],"slot_start_utc")
        self.assertEqual(a[0]["room_source"],"HA_MINUTE_SNAPSHOT")
        self.assertEqual(a[0]["room"],live["room"])
        live["room"]=None
        from ems_gpt_hp.learning_store import ROOM_SOURCES
        a=augment_room_history(merged,[live],[q[START]],
                 [{"period_start_utc":START,"room_c":21.5,"source":ROOM_SOURCES[15]}],"slot_start_utc")
        self.assertEqual(a[0]["room_source"],ROOM_SOURCES[15])
        self.assertEqual(a[0]["room"],21.5)

    def test_malformed_event_order_remains_error(self):
        d,e=fixture(12);e[FLAG]+=[[A+420800,"off"],[A+420000,"unknown"]]
        with self.assertRaises(ValueError):rows(d,e)

class FlagBridgeLearningScheduler(unittest.TestCase):
    def test_recovered_quarter_retrains_existing_model_once_and_retries_failure(self):
        import threading
        from unittest.mock import Mock
        from ems_gpt_hp.learning_app import ResearchWorker,Status
        from test_learning_app import options
        s=Status();stop=threading.Event()
        s.update(database="CONNECTED",finalized_minute_utc=(NOW-timedelta(minutes=1)).isoformat(),
                 recovery_imported={"quarters":1,"hours":0})
        store=Mock();store.materialize.return_value={"caught_up":True}
        store.latest_run.return_value={"finished_at_utc":NOW,"status":"RESEARCH_COMPLETE"}
        store.latest_forecast_batch.return_value={"issued_at_utc":NOW,"status":"RESEARCH_COMPLETE","model_kind":"QUARTER_HOUR_CO_0.5.2"}
        store.seed_counts.return_value={"quarters":1,"hours":0}
        d,e=fixture(12);interval(e,FLAG);q,_=rows(d,e)
        store.quarters.return_value=[q[START]];store.forecast_quarters.return_value=[q[START]]
        worker=ResearchWorker(options(),store,s,stop,clock=lambda:NOW)
        store.record_learning.side_effect=[RuntimeError("test SQL failure"),None]
        worker.tick();self.assertEqual(worker.recovery_quarters,0)
        worker.tick();self.assertEqual(worker.recovery_quarters,1)
        worker.tick()
        self.assertEqual(store.record_learning.call_count,2)
        self.assertEqual(store.record_learning.call_args.args[0]["flag_bridged_quarters"],1)
        store.record_forecast.assert_not_called()
