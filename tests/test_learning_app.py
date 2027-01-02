import json
import threading
import tempfile
from contextlib import nullcontext
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.request import urlopen, Request
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
from zoneinfo import ZoneInfo
from ems_gpt_hp.learning_data import (NUMERIC, FLAGS, HA_STATE_URL, UNITS, decode_snapshot,
    aggregate_slot, summarize, validate_entities, get_states, NoRedirect, day_bounds, as_quarters)
from ems_gpt_hp.learning_store import DBConfig, Store, FIELDS, PREFIX, _insert
from ems_gpt_hp.learning_service import evaluate_learning,evaluate_quarterly
from ems_gpt_hp.learning_app import Options, Status, Collector, SQLWriter, ResearchWorker, ContinuityMonitor, make_handler

from ems_gpt_hp.learning_spool import FileSpool

UTC=timezone.utc
START=datetime(2026,12,24,8,tzinfo=UTC)
TZ=ZoneInfo("Europe/Warsaw")
MAPPING={k:"sensor."+k for k in NUMERIC+FLAGS}
VALUES=dict(outdoor=-3,inlet=28,outlet=32,flow=12,freq=40,heat=4,electric=1.2,
            dhw=0,cool=0,room=21,rh=80,garden=-3,pv=0,wind=8)
FVALUES=dict(zip(FLAGS,["off","Room","Heating","off","off","off"]))
ROOT=Path(__file__).resolve().parents[1]

def states(t,values=None,flags=None):
    v={**VALUES,**(values or {})};f={**FVALUES,**(flags or {})}
    return [{"entity_id":MAPPING[k],"state":str(x),"attributes":{"unit_of_measurement":UNITS[k]},
             "last_reported":t.isoformat()} for k,x in v.items()]+[
            {"entity_id":MAPPING[k],"state":x} for k,x in f.items()]

def minutes(start=START,values=None,flags=None,n=15):
    return [decode_snapshot(states(start+timedelta(minutes=i),values,flags),
                     MAPPING,start+timedelta(minutes=i,seconds=2)) for i in range(n)]

def options(**kw):
    return Options.load(dict(mode="learning",db_host="core-mariadb",db_port=3306,
         db_name="ems_gpt",db_user="ems_gpt_hp_app",db_password="test-only",
         timezone="Europe/Warsaw",core_calendar_enabled=True,history_days=40,
         learning_interval_hours=24,forecast_interval_hours=6,entities=MAPPING,**kw))

class TestSnapshot(unittest.TestCase):
    def test_numeric_zero_is_measurement(self):
        r=decode_snapshot(states(START),MAPPING,START)
        self.assertEqual(r["dhw"],0);self.assertEqual(r["numeric_present"],14)
        self.assertEqual(r["threeway_valve_state"],"ROOM")
    def test_invalid_freshness_unit_and_unknown(self):
        s=states(START,{"heat":"nan","electric":"unavailable"},{"defrosting_state":"unknown"})
        next(x for x in s if x["entity_id"]==MAPPING["freq"])["last_reported"]=(START-timedelta(minutes=6)).isoformat()
        next(x for x in s if x["entity_id"]==MAPPING["outlet"])["attributes"]["unit_of_measurement"]="°F"
        next(x for x in s if x["entity_id"]==MAPPING["room"])["last_reported"]=(START+timedelta(minutes=1)).isoformat()
        s=[x for x in s if x["entity_id"]!=MAPPING["flow"]]
        s.append({"entity_id":"sensor.private","state":"private secret","attributes":{}})
        r=decode_snapshot(s,MAPPING,START)
        for k in ("heat","electric","freq","outlet","room","flow"):self.assertIsNone(r[k])
        self.assertEqual(r["defrosting_state"],"UNKNOWN")
        self.assertNotIn("private secret",json.dumps(r,default=str))
    def _room_at_age(self,age,at=START,values=None):
        data=states(at,values)
        next(s for s in data if s["entity_id"]==MAPPING["room"])["last_reported"]=(at-timedelta(seconds=age)).isoformat()
        return decode_snapshot(data,MAPPING,at)
    def test_room_event_driven_valid_without_age_limit(self):
        for age in (0,3601,11820,6*3600,7*3600,11*3600,43200,43201,
                    24*3600,3*86400,7*86400,40*86400):
            with self.subTest(age=age):
                row=self._room_at_age(age)
                quality=json.loads(row["quality_json"])
                meta=quality["room_report"]
                self.assertEqual(row["room"],VALUES["room"])
                self.assertEqual(row["numeric_present"],14)
                self.assertNotIn("room",quality["issues"])
                self.assertEqual(meta["age_seconds"],age)
                self.assertEqual(meta["reported_at_utc"],(START-timedelta(seconds=age)).isoformat())
                self.assertTrue(meta["fresh_for_learning"])
                self.assertIsNone(meta["max_age_seconds"])
                self.assertEqual(meta["state_evidence"],"HELD_HA_STATE" if age>=60 else "RECENT_HA_REPORT")

    def test_room_stable_full_quarter_across_previous_expiration_and_days(self):
        # The HP channels remain fresh; room keeps the same original report.
        for start_age in (11*3600,43200-14*60,43200-13*60,3*86400,40*86400):
            with self.subTest(start_age=start_age):
                rows=[self._room_at_age(start_age+60*i,at=START+i*timedelta(minutes=1)) for i in range(15)]
                quarter=aggregate_slot(rows,START)
                self.assertEqual(quarter["room"],21)
                self.assertEqual(quarter["quality_status"],"COMPLETE_SNAPSHOT")
                self.assertEqual(quarter["sample_count"],15)
                self.assertAlmostEqual(quarter["co_electric_kwh"],.3)
    def test_other_channels_freshness_unchanged(self):
        data=states(START)
        for k,age in (("freq",301),("garden",3601),("rh",3601),("pv",3601),("wind",3601)):
            next(s for s in data if s["entity_id"]==MAPPING[k])["last_reported"]=(START-timedelta(seconds=age)).isoformat()
        row=decode_snapshot(data,MAPPING,START)
        for k in ("freq","pv","wind"):
            self.assertIsNone(row[k])
            self.assertEqual(json.loads(row["quality_json"])["issues"][k],"STALE_OR_FUTURE")
        self.assertEqual(row["garden"],VALUES["garden"])
        self.assertEqual(row["rh"],VALUES["rh"])
        self.assertNotIn("garden",json.loads(row["quality_json"])["issues"])
        self.assertEqual(row["room"],21)

    def test_all_temperature_channels_are_not_expired_by_unchanged_state(self):
        for age in (301,3601,3*86400,40*86400):
            data=states(START)
            for k in ("outdoor","inlet","outlet","room","garden"):
                next(s for s in data if s["entity_id"]==MAPPING[k])["last_reported"]=(START-timedelta(seconds=age)).isoformat()
            row=decode_snapshot(data,MAPPING,START)
            for k in ("outdoor","inlet","outlet","room","garden"):
                self.assertEqual(row[k],VALUES[k])
                self.assertNotIn(k,json.loads(row["quality_json"])["issues"])
            self.assertEqual(row["numeric_present"],14)

    def test_held_humidity_remains_valid_and_full_quarter(self):
        for age in (0,3601,3*86400,40*86400):
            rows=[]
            for minute in range(15):
                at=START+timedelta(minutes=minute)
                data=states(at)
                next(s for s in data if s["entity_id"]==MAPPING["rh"])["last_reported"]=(START-timedelta(seconds=age)).isoformat()
                row=decode_snapshot(data,MAPPING,at)
                self.assertEqual(row["rh"],VALUES["rh"])
                self.assertNotIn("rh",json.loads(row["quality_json"])["issues"])
                rows.append(row)
            self.assertEqual(aggregate_slot(rows,START)["rh"],VALUES["rh"])

    def test_humidity_invalid_unavailable_missing_unit_and_future_rejected(self):
        for change in ({"state":"unknown"},{"state":"unavailable"},{"state":"nan"},{"state":"-1"},
                       {"state":"101"},{"attributes":{"unit_of_measurement":"g/m³"}},
                       {"last_reported":(START+timedelta(minutes=1)).isoformat()},
                       {"last_reported":"bad"}):
            with self.subTest(change=change):
                data=states(START)
                next(s for s in data if s["entity_id"]==MAPPING["rh"]).update(change)
                row=decode_snapshot(data,MAPPING,START)
                self.assertIsNone(row["rh"])
                self.assertIn("rh",json.loads(row["quality_json"])["issues"])
        data=[s for s in states(START) if s["entity_id"]!=MAPPING["rh"]]
        self.assertIsNone(decode_snapshot(data,MAPPING,START)["rh"])

    def test_temperature_does_not_accept_unavailable_missing_unit_or_future(self):
        for k in ("outdoor","inlet","outlet","room","garden"):
            for change in ({"state":"unavailable"},{"attributes":{"unit_of_measurement":"°F"}},
                           {"last_reported":(START+timedelta(minutes=1)).isoformat()}):
                data=states(START)
                next(s for s in data if s["entity_id"]==MAPPING[k]).update(change)
                row=decode_snapshot(data,MAPPING,START)
                self.assertIsNone(row[k])
                self.assertIn(k,json.loads(row["quality_json"])["issues"])
    def test_room_new_report_resets_age_and_unavailable_never_held(self):
        self.assertEqual(self._room_at_age(7*86400)["room"],21)
        self.assertEqual(self._room_at_age(0,values={"room":21.5})["room"],21.5)
        row=self._room_at_age(7*86400,values={"room":"unavailable"})
        self.assertIsNone(row["room"])
        self.assertIsNone(json.loads(row["quality_json"])["room_report"])
        missing=[s for s in states(START) if s["entity_id"]!=MAPPING["room"]]
        self.assertIsNone(decode_snapshot(missing,MAPPING,START)["room"])
    def test_room_fresh_value_and_invalid_metadata(self):
        good=decode_snapshot(states(START),MAPPING,START)
        self.assertTrue(json.loads(good["quality_json"])["room_report"]["fresh_for_learning"])
        self.assertEqual(good["room"],VALUES["room"])
        for bad in ("unknown","unavailable","nan","1000"):
            r=decode_snapshot(states(START,{"room":bad}),MAPPING,START)
            self.assertIsNone(json.loads(r["quality_json"])["room_report"])
            self.assertIsNone(r["room"])
        for field,value in (("last_reported",(START+timedelta(minutes=1)).isoformat()),("last_reported","bad"),
                            ("attributes",{"unit_of_measurement":"°F"})):
            data=states(START)
            next(s for s in data if s["entity_id"]==MAPPING["room"])[field]=value
            r=decode_snapshot(data,MAPPING,START)
            self.assertIsNone(json.loads(r["quality_json"])["room_report"])
            self.assertIsNone(r["room"])
    def test_garden_outdoor_alias(self):
        mapping={**MAPPING,"outdoor":MAPPING["garden"]}
        self.assertEqual(validate_entities(mapping),mapping)
        data=[r for r in states(START) if r["entity_id"]!=MAPPING["outdoor"]]
        garden=next(r for r in data if r["entity_id"]==MAPPING["garden"])
        garden["last_reported"]=(START-timedelta(minutes=30)).isoformat()
        row=decode_snapshot(data,mapping,START)
        self.assertEqual(row["outdoor"],row["garden"])
        self.assertEqual(row["outdoor"],VALUES["garden"])
        shared=decode_snapshot(data,mapping,START,skip={"outdoor","room"})
        self.assertIsNone(shared["outdoor"])
        self.assertEqual(shared["garden"],VALUES["garden"])
        with self.assertRaises(ValueError):
            validate_entities({**mapping,"rh":MAPPING["garden"]})
        garden["state"]="unavailable"
        row=decode_snapshot(data,mapping,START)
        self.assertIsNone(row["garden"])
        self.assertIsNone(row["outdoor"])

    def test_duplicates_and_mapping_rejected(self):
        with self.assertRaises(ValueError):decode_snapshot(states(START)*2,MAPPING,START)
        for bad in [{**MAPPING,"room":"switch.pump"},{**MAPPING,"room":MAPPING["outlet"]},
                    {**MAPPING,"room":"sensor.room?foo"}]:
            with self.assertRaises(ValueError):validate_entities(bad)
    def test_read_only_template(self):
        with patch("ems_gpt_hp.learning_data.urllib.request.build_opener") as build:
            op=build.return_value
            op.open.return_value.__enter__.return_value.read.return_value=b'[]'
            self.assertEqual(get_states("test-token",MAPPING),[])
            req=op.open.call_args.args[0]
            self.assertEqual(req.full_url,HA_STATE_URL)
            self.assertEqual(req.get_method(),"POST")
            tpl=json.loads(req.data)["template"]
            self.assertIn("last_reported.isoformat()",tpl)
            self.assertIn("states[eid]",tpl)
            self.assertIn("friendly_name",tpl)
            for eid in MAPPING.values():self.assertIn(eid,tpl)
            self.assertNotIn("services",req.full_url)
            self.assertNotIn("call_service",tpl)
            self.assertEqual(req.get_header("Authorization"),"Bearer test-token")
            self.assertIsInstance(build.call_args.args[0],NoRedirect)
        with self.assertRaises(ValueError):get_states("",MAPPING)
        with self.assertRaises(ValueError):NoRedirect().redirect_request()
    def test_full_quarter_mode_and_energy(self):
        q=aggregate_slot(minutes(),START,"core-id")
        self.assertEqual(q["core_slot_id"],"core-id")
        self.assertEqual(q["mode"],"HEAT")
        self.assertAlmostEqual(q["co_electric_kwh"],.3)
        self.assertEqual(q["co_thermal_kwh"],1)
        self.assertEqual(q["defrost_sample_minutes"],0)
        self.assertEqual(q["quality_status"],"COMPLETE_SNAPSHOT")
    def test_partial_and_empty_no_invention(self):
        for n in (0,1,14):
            r=aggregate_slot(minutes(n=n),START)
            self.assertEqual(r["sample_count"],n)
            for k in ("co_electric_kwh","co_thermal_kwh","defrost_sample_minutes","room"):
                self.assertIsNone(r[k])
            self.assertEqual(r["mode"],"UNKNOWN")
        q=aggregate_slot(minutes(values={"heat":0,"freq":0,"electric":0}),START)
        self.assertEqual(q["co_electric_kwh"],0)
        self.assertEqual(q["mode"],"IDLE")
    def test_missing_channel_keeps_other_measured_channels(self):
        q=aggregate_slot(minutes(values={"electric":"unknown"}),START)
        self.assertIsNone(q["co_electric_kwh"])
        self.assertEqual(q["co_thermal_kwh"],1)
        self.assertEqual(q["quality_status"],"PARTIAL")
    def test_sampled_defrost_and_mixed(self):
        m=minutes();m[2]["defrosting_state"]="ON"
        q=aggregate_slot(m,START)
        self.assertEqual(q["mode"],"DEFROST")
        self.assertEqual(q["defrost_sample_minutes"],1)
        m[3]["defrosting_state"]="UNKNOWN"
        self.assertIsNone(aggregate_slot(m,START)["defrost_sample_minutes"])
        q=aggregate_slot(minutes(flags={"threeway_valve_state":"Tank"}),START)
        self.assertEqual(q["mode"],"DHW")
        self.assertIsNone(q["signed_water_proxy_kw"])
    def test_duplicate_and_misdated_samples(self):
        for data in [minutes()+minutes(n=1),minutes(START+timedelta(minutes=15))]:
            with self.assertRaises(ValueError):aggregate_slot(data,START)
    def test_rollup_totals_and_partial_distinction(self):
        q=[aggregate_slot(minutes(START+timedelta(minutes=15*i)),START+timedelta(minutes=15*i)) for i in range(4)]
        self.assertAlmostEqual(summarize(q,4)["co_electric_kwh"],1.2)
        self.assertAlmostEqual(summarize(q,4)["cop"],4/1.2)
        day=summarize(q,96)
        self.assertIsNone(day["co_electric_kwh"])
        self.assertAlmostEqual(day["known_co_electric_kwh"],1.2)
        q[3]["co_electric_kwh"]=None
        self.assertIsNone(summarize(q,4)["cop"])
    def test_dst_day_bounds(self):
        for date,h in [("2026-03-29",23),("2026-10-25",25),("2026-12-24",24)]:
            a,b=day_bounds(date,TZ)
            self.assertEqual((b-a).total_seconds(),3600*h)
    def test_learning_input_explicit_gaps(self):
        end=START+timedelta(hours=1)
        a=aggregate_slot(minutes(),START)
        rows=as_quarters([a],end,14)
        self.assertEqual(len(rows),4)
        self.assertIsNone(rows[1].electric)
        self.assertEqual(rows[1].mode,"UNKNOWN")

class TestLearning(unittest.TestCase):
    def test_history_gates(self):
        r,rows=evaluate_learning([aggregate_slot(minutes(),START)],START+timedelta(minutes=15),40)
        self.assertEqual(r["status"],"INSUFFICIENT_HISTORY")
        self.assertFalse(r["actuation"]);self.assertEqual(len(rows),1)
        self.assertEqual(evaluate_quarterly([],START)["steps"],[])
    def test_missing_week_not_accepted(self):
        r,_=evaluate_learning([aggregate_slot(minutes(),START)],START+timedelta(days=7),40)
        self.assertIsNone(r["hybrid"]["model_parameters"])
    def test_quarter_sql_naive_utc_conversion(self):
        rows = [dict(slot_start_utc=(START-timedelta(minutes=15*i)).replace(tzinfo=None),
            source="HA_MINUTE_SNAPSHOT",sample_count=15,expected_samples=15,
            co_electric_kwh=0.275,outdoor=-3,co_thermal_kwh=1.0,
            inlet=28,outlet=32,dhw_electric_kwh=0,cool_electric_kwh=0)
            for i in range(14*96,0,-1)]
        r=evaluate_quarterly(rows,START)
        self.assertEqual(len(r["steps"]),192)
        self.assertEqual(r["resolution_minutes"],15)
        self.assertFalse(r["actuation"])
    def test_only_learning_options(self):
        with self.assertRaises(ValueError):
            Options.load({"mode":"control"})
        self.assertEqual(options().timezone.key,"Europe/Warsaw")

class TestStore(unittest.TestCase):
    def test_sql_names_no_learning_and_no_core_target(self):
        sql=(ROOT/"ems_gpt_hp/sql/schema.sql").read_text()
        self.assertEqual(PREFIX,"ems_gpt_hp_")
        self.assertNotIn("ems_gpt_hp_learning_",sql)
        self.assertNotIn("ems_gpt_hp_schedule",sql)
        for f in FIELDS:self.assertIn("CREATE TABLE IF NOT EXISTS "+PREFIX+f+" ",sql)
        cur=Mock()
        with self.assertRaises(ValueError):_insert(cur,"schedule",{})
        with self.assertRaises(ValueError):_insert(cur,"schema",{})
        _insert(cur,"samples",minutes(n=1)[0],immutable=True)
        query,args=cur.execute.call_args.args
        self.assertIn("INSERT INTO ems_gpt_hp_samples",query)
        self.assertIn("ON DUPLICATE KEY UPDATE minute_start_utc=minute_start_utc",query)
        self.assertEqual(len(args),len(FIELDS["samples"]))
        self.assertNotIn("HA_GET_STATES",query)
    def test_optional_calendar_error(self):
        cur=Mock();cur.execute.side_effect=Exception(1142,"no permission")
        s=Store(DBConfig("localhost",3306,"ems_gpt","hp","test",True))
        self.assertIsNone(s._calendar(cur,START))
        self.assertEqual(s.core_status,"CALENDAR_UNAVAILABLE")
        cur.execute.side_effect=Exception(2013,"lost connection")
        with self.assertRaises(Exception):s._calendar(cur,START)
    def test_forecast_persists_192_quarter_slots(self):
        calls=[]
        class Cursor:
            def __enter__(self):return self
            def __exit__(self,*args):return False
            def execute(self,query,args):calls.append((query,args))
        class Connection:
            def cursor(self):return Cursor()
        store=Store(DBConfig("localhost",3306,"ems_gpt","hp","test",False))
        store.connection=lambda:nullcontext(Connection())
        origin=START.replace(minute=0,second=0,microsecond=0)
        steps=[{"start_utc":(origin+timedelta(minutes=15*i)).isoformat(),
                "candidate_kwh":0.15,"core_proxy_kwh":0.15,
                "persistence_24h_mean_kwh":0.15} for i in range(192)]
        store.record_forecast({"status":"RESEARCH_COMPLETE","steps":steps},origin)
        self.assertEqual(len(calls),193)
        self.assertIn("ems_gpt_hp_forecast_batches",calls[0][0])
        self.assertTrue(all("ems_gpt_hp_forecast_slots" in query for query,_ in calls[1:]))
        self.assertEqual(calls[-1][1][1],(origin+timedelta(minutes=15*191)).replace(tzinfo=None))

class TestWorker(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.spool=FileSpool(tmp.name)
    def test_tick_deduplicates_poll_and_gates_learning(self):
        store=Mock();store.seed_counts.return_value={};store.materialize.return_value={"caught_up":True,"processed":0}
        store.latest_run.return_value={"finished_at_utc":START,"status":"INSUFFICIENT_HISTORY"}
        store.latest_forecast_batch.return_value={"issued_at_utc":START,"status":"INSUFFICIENT_HISTORY","model_kind":"QUARTER_HOUR_CO_0.5.2"}
        reader=Mock(return_value=states(START));status=Status()
        w=Collector(options(),self.spool,status,threading.Event(),token="test",state_reader=reader,clock=lambda:START)
        w.tick();w.tick();SQLWriter(options(),store,self.spool,status,threading.Event(),clock=lambda:START).tick()
        ResearchWorker(options(),store,status,threading.Event(),clock=lambda:START).tick()
        reader.assert_called_once_with("test",MAPPING);store.add_sample.assert_called_once()
        self.assertEqual(status.get()["collector"],"COLLECTING")
        store.record_learning.assert_not_called()
    def test_no_insert_when_schema_missing(self):
        store=Mock();store.check_schema.side_effect=RuntimeError()
        reader=Mock(return_value=states(START));s=Status(self.spool)
        w=Collector(options(),self.spool,s,threading.Event(),token="test",state_reader=reader,clock=lambda:START)
        w.tick();SQLWriter(options(),store,self.spool,s,threading.Event(),clock=lambda:START).tick()
        reader.assert_called_once();store.add_sample.assert_not_called()
        self.assertEqual(self.spool.view()["pending_samples"],1)
        self.assertEqual(s.get()["database"],"SCHEMA_OR_CONNECTION_ERROR")
    def test_no_delayed_or_backdated_sample(self):
        store=Mock();store.materialize.return_value={"caught_up":False,"processed":1}
        reader=Mock();s=Status()
        w=Collector(options(),self.spool,s,threading.Event(),token="test",state_reader=reader,
                 clock=lambda:START+timedelta(seconds=40))
        w.tick();reader.assert_not_called();store.add_sample.assert_not_called()
        self.assertEqual(s.get()["collector"],"MISSED_DEADLINE")

class TestWeb(unittest.TestCase):
    def request(self,path,method="GET",allowed="127.0.0.1",db=True,spool=None,weather_store=None):
        s=Status(spool);store=Mock();store.overview.return_value={};store.hourly.return_value=[]
        store.forecast_view.return_value={"batch":None,"steps":[],"resolution_minutes":15}
        store.temperature_view.return_value={"contract":"CORE_TEMPERATURE_VIEW_V1","status":"LEGACY","quarters":[]}
        if db:s.update(database="CONNECTED")
        server=ThreadingHTTPServer(("127.0.0.1",0),make_handler(store,s,TZ,allowed_ip=allowed,clock=lambda:START,weather_store=weather_store))
        thread=threading.Thread(target=server.serve_forever,args=(.01,),daemon=True);thread.start()
        try:
            url=f"http://127.0.0.1:{server.server_port}"+path
            try:r=urlopen(Request(url,method=method,headers={"X-Forwarded-For":"172.30.32.2"}))
            except HTTPError as e:r=e
            with r:return r.code,r.read(),dict(r.headers)
        finally:server.shutdown();server.server_close();thread.join()
    def test_status_outbox_visible_even_without_sql(self):
        with tempfile.TemporaryDirectory() as tmp:
            spool=FileSpool(tmp);spool.append(START,minutes(n=1)[0])
            code,body,_=self.request("/api/status",db=False,spool=spool)
            self.assertEqual(code,200)
            status=json.loads(body)
            self.assertEqual(status["outbox"]["pending_samples"],1)
            self.assertEqual(status["outbox"]["oldest_pending_utc"],START.isoformat())
            self.assertEqual(status["outbox"]["status"],"PENDING")
            self.assertIsNone(status["data"])
            self.assertNotIn("sample",status["outbox"])
            self.assertFalse(status["actuation"])

    def test_web_assets_and_status(self):
        code,b,h=self.request("/")
        self.assertEqual(code,200);self.assertIn(b"EMS-GPT HP",b)
        self.assertIn("default-src 'self'",h["Content-Security-Policy"])
        self.assertEqual(self.request("/app.js")[0],200)
        code,img,headers=self.request("/icon.png")
        self.assertEqual(code,200);self.assertEqual(headers["Content-Type"],"image/png")
        self.assertTrue(img.startswith(bytes.fromhex("89504e470d0a1a0a")))
        c,b,_=self.request("/api/status")
        self.assertEqual(c,200);self.assertFalse(json.loads(b)["actuation"])
    def test_forbidden_methods_and_peer(self):
        for m in ("POST","PUT","PATCH","DELETE"):
            self.assertEqual(self.request("/api/status",m)[0],405)
        self.assertEqual(self.request("/api/status",allowed="172.30.32.2")[0],403)
        self.assertEqual(self.request("/../config.yaml")[0],404)
    def test_weather_archive_endpoint_ingress_read_only(self):
        weather=Mock();sid="a"*64
        weather.snapshot.return_value={"metadata":{"snapshot_id":sid},"raw_response_base64":"YWJj","slots":[]}
        p="/api/weather/snapshot?id="+sid
        code,body,_=self.request(p,weather_store=weather,db=False)
        self.assertEqual(code,200);self.assertEqual(json.loads(body)["metadata"]["snapshot_id"],sid)
        weather.snapshot.assert_called_once_with(sid)
        for path in ("/api/weather/snapshot",p+"&id="+sid,"/api/weather/snapshot?id=../../config.yaml"):
            self.assertEqual(self.request(path,weather_store=weather)[0],400)
        self.assertEqual(self.request(p,"POST",weather_store=weather)[0],405)
        self.assertEqual(self.request(p,allowed="172.30.32.2",weather_store=weather)[0],403)
        weather.snapshot.return_value=None
        self.assertEqual(self.request(p,weather_store=weather)[0],404)
        weather.snapshot.side_effect=RuntimeError("private error")
        c,b,_=self.request(p,weather_store=weather);self.assertEqual(c,503);self.assertNotIn(b"private error",b)

    def test_shared_temperature_api_is_ingress_read_only(self):
        code,body,headers=self.request("/api/temperatures")
        self.assertEqual(code,200)
        self.assertEqual(json.loads(body)["contract"],"CORE_TEMPERATURE_VIEW_V1")
        self.assertEqual(headers["Cache-Control"],"no-store")
        self.assertEqual(self.request("/api/temperatures?hours=1")[0],400)
        self.assertEqual(self.request("/api/temperatures","POST")[0],405)
        self.assertEqual(self.request("/api/temperatures",allowed="172.30.32.2")[0],403)

    def test_monitor_reports_ingress_and_no_actuation(self):
        for endpoint in ("/api/forecast-comparison","/api/daily-balance"):
            code,body,headers=self.request(endpoint)
            self.assertEqual(code,200)
            self.assertFalse(json.loads(body)["actuation"])
            self.assertEqual(headers["Cache-Control"],"no-store")
            self.assertEqual(self.request(endpoint+"?hours=1")[0],400)
            self.assertEqual(self.request(endpoint,"POST")[0],405)
            self.assertEqual(self.request(endpoint,allowed="172.30.32.2")[0],403)

    def test_api_query_validation_and_db_state(self):
        self.assertEqual(self.request("/api/history?hours=1")[0],400)
        self.assertEqual(self.request("/api/history?hours=24&hours=48")[0],400)
        self.assertEqual(self.request("/api/history?hours=720")[0],200)
        self.assertEqual(self.request("/api/forecast")[0],200)
        self.assertEqual(self.request("/api/history",db=False)[0],503)

