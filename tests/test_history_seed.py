import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock,patch
from ems_gpt_hp.history_seed import build_seed,write_sql,load_exports,QUARTER_SOURCE,HOUR_SOURCE
from ems_gpt_hp.learning_store import merge_history,Store,DBConfig,_insert
from ems_gpt_hp.learning_service import evaluate_learning,evaluate_quarterly
from ems_gpt_hp.learning_data import aggregate_slot,NUMERIC,UNITS,FLAGS,get_states
from ems_gpt_hp.learning_app import Collector,SQLWriter,ResearchWorker,Status
from ems_gpt_hp.learning_spool import FileSpool
from test_learning_app import START,VALUES,FVALUES,MAPPING,minutes,options,states
import threading

def fixture(n=3):
    a=int(START.timestamp()*1000)
    data={"five":{k:{"unit":UNITS[k],"rows":[[a+i*300000,a+(i+1)*300000,VALUES[k]] for i in range(n)]} for k in NUMERIC},
          "hour":{k:{"unit":UNITS[k],"rows":[[a,a+3600000,VALUES[k]]]} for k in NUMERIC}}
    ev={k:[[a,FVALUES[k]]] for k in FLAGS}
    return data,ev

def build(data,ev):
    return build_seed(data,ev,START,START+timedelta(minutes=15),START,
                      START+timedelta(hours=1),now=START+timedelta(hours=2))

class TestSeed(unittest.TestCase):
    def test_native_intervals_and_mode(self):
        q,h=build(*fixture())
        self.assertEqual(len(q),1);self.assertEqual(len(h),1)
        self.assertEqual(q[0]["mode"],"HEAT")
        self.assertEqual(q[0]["source"],QUARTER_SOURCE)
        self.assertEqual(h[0]["co_electric_kwh"],VALUES["electric"])
        self.assertEqual(h[0]["source"],HOUR_SOURCE)
        self.assertNotIn("sample_count",q[0])
    def test_missing_interval_missing_channel(self):
        data,ev=fixture();data["five"]["electric"]["rows"].pop()
        q,h=build(data,ev)
        self.assertIsNone(q[0]["electric"]);self.assertEqual(q[0]["mode"],"UNKNOWN")
        self.assertEqual(h[0]["co_electric_kwh"],VALUES["electric"])
    def test_no_backfill_flag_initial(self):
        d,e=fixture();e[FLAGS[0]][0][0]+=300000
        self.assertEqual(build(d,e)[0][0]["mode"],"UNKNOWN")
    def test_duplicate_bad_unit_or_misalignment_rejected(self):
        for kind,mut in [("hour",lambda r:r["rows"].append(r["rows"][0])),("five",lambda r:r.update(unit="W")),
                         ("hour",lambda r:r["rows"][0].__setitem__(0,r["rows"][0][0]+1))]:
            d,e=fixture();mut(d[kind]["electric"])
            with self.assertRaises(ValueError):build(d,e)
    def test_future_or_naive_rejected(self):
        d,e=fixture()
        with self.assertRaises(ValueError):
            build_seed(d,e,START,START+timedelta(minutes=15),START,START+timedelta(hours=1),now=START)
        with self.assertRaises(ValueError):
            build_seed(d,e,START.replace(tzinfo=None),START+timedelta(minutes=15),START,START+timedelta(hours=1))
    def test_no_rows_invented_for_hour_only(self):
        d,e=fixture();d["five"]={}
        self.assertEqual(build(d,e)[0],[])
    def test_seed_sql_fixed_targets_idempotence(self):
        q,h=build(*fixture())
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"seed.sql";write_sql(p,q,h);s=p.read_text()
        self.assertIn("INSERT INTO ems_gpt_hp_history_15",s)
        self.assertIn("INSERT INTO ems_gpt_hp_history_hourly",s)
        self.assertIn("ON DUPLICATE KEY UPDATE slot_start_utc=slot_start_utc",s)
        self.assertNotIn("ems_gpt_hp_samples",s);self.assertNotIn("ems_gpt_core",s)
        with self.assertRaises(ValueError):_insert(Mock(),"history_15",q[0])
    def test_merge_prefers_reliable_live_no_mix(self):
        seed=build(*fixture())[0][0]
        live=aggregate_slot(minutes(),START)
        self.assertEqual(merge_history([live],[seed],"slot_start_utc")[0]["source"],"HA_MINUTE_SNAPSHOT")
        live["electric"]=None
        self.assertEqual(merge_history([live],[seed],"slot_start_utc"),[seed])
        h=build(*fixture())[1][0]
        self.assertEqual(merge_history([dict(h,co_electric_kwh=None)],[h],"hour_start_utc"),[h])
    def test_history_source_reported_not_live(self):
        q,h=build(*fixture())
        r,_=evaluate_learning(q,START+timedelta(minutes=15),40)
        self.assertEqual(r["data_origin"],QUARTER_SOURCE)
        self.assertEqual(r["history_counts"],{QUARTER_SOURCE:1})
        r=evaluate_quarterly(q,START+timedelta(minutes=15))
        self.assertEqual(r["source"],"PAST_MEASUREMENTS_WITH_HA_RECORDER")
    def test_optional_db_permission_and_transport(self):
        s=Store(DBConfig("localhost",3306,"ems_gpt","hp","test",False))
        c=Mock()
        for code in (1142,1146):
            c.execute.side_effect=Exception(code,"error")
            self.assertEqual(s._history(c,"history_15","slot_start_utc",START,START,QUARTER_SOURCE),[])
        c.execute.side_effect=Exception(2013,"lost")
        with self.assertRaises(Exception):s._history(c,"history_15","slot_start_utc",START,START,QUARTER_SOURCE)
        with self.assertRaises(ValueError):s._history(c,"anything","slot_start_utc",START,START,QUARTER_SOURCE)
    def test_seed_retries_previous_short_history_once(self):
        s=Mock();s.seed_counts.return_value={"quarters":672,"hours":960}
        s.materialize.return_value={"caught_up":True}
        s.latest_run.return_value={"finished_at_utc":START,"status":"INSUFFICIENT_HISTORY"}
        s.latest_forecast_batch.return_value={"issued_at_utc":START,"status":"INSUFFICIENT_HISTORY","model_kind":"QUARTER_HOUR_CO_0.5.2"}
        s.quarters.return_value=[];s.forecast_quarters.return_value=[];s.hourly.return_value=[]
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);spool=FileSpool(tmp.name)
        status=Status(spool);stop=threading.Event()
        collector=Collector(options(),spool,status,stop,token="test",state_reader=lambda *_:states(START),clock=lambda:START)
        w=ResearchWorker(options(),s,status,stop,clock=lambda:START)
        collector.tick();SQLWriter(options(),s,spool,status,stop,clock=lambda:START).tick();w.tick();w.tick()
        s.record_learning.assert_called_once();s.record_forecast.assert_called_once()
    def test_template_injection_prevented_before_network(self):
        with patch("ems_gpt_hp.learning_data.urllib.request.build_opener") as op:
            with self.assertRaises(ValueError):get_states("token",dict(MAPPING,room="sensor.x%}{{service()}}"))
            op.assert_not_called()
