"""Real isolated MariaDB integration. Never points at a user's database."""
import os
import secrets
import unittest
from datetime import timedelta
from pathlib import Path
from ems_gpt_hp.learning_store import DBConfig, Store
from test_learning_app import START, TZ, minutes

@unittest.skipUnless(os.environ.get("HP_SQL_INTEGRATION")=="1","isolated MariaDB CI service required")
class MariaDBIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import pymysql
        cls.pymysql=pymysql
        cls.admin=pymysql.connect(host="127.0.0.1",port=3306,user="root",
          password=os.environ["HP_SQL_ROOT_PASSWORD"],database="ems_gpt_hp_ci",autocommit=True)
        app_password=secrets.token_urlsafe(24)
        root=Path(__file__).resolve().parents[1]/"ems_gpt_hp/sql"
        with cls.admin.cursor() as c:
            c.execute("ALTER DATABASE ems_gpt_hp_ci CHARACTER SET utf8mb4 COLLATE utf8mb4_uca1400_ai_ci")
            c.execute("""CREATE TABLE ems_gpt_planner_traces (
                attempt_id VARCHAR(36) PRIMARY KEY, run_id VARCHAR(36) NULL,
                created_at DATETIME(6) NOT NULL, status VARCHAR(24) NOT NULL,
                trace_json LONGTEXT NOT NULL, ungranted_sentinel VARCHAR(32) NULL,
                INDEX ix_planner_traces_time(created_at)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""")
            c.execute("CREATE TABLE ems_gpt_hp_schedule (id INT PRIMARY KEY, sentinel INT)")
            c.execute("INSERT INTO ems_gpt_hp_schedule VALUES (1,123)")
            c.execute("CREATE TABLE ems_gpt_core_slot_calendar (slot_id VARCHAR(32) PRIMARY KEY, slot_start_utc DATETIME(6) UNIQUE)")
            c.execute("INSERT INTO ems_gpt_core_slot_calendar VALUES (%s,%s)",("core-quarter-test",START.replace(tzinfo=None)))
            for _ in range(2):
                for statement in ((root/"schema.sql").read_text()+"\n"+(root/"history.sql").read_text()+"\n"+
                                   (root/"history_recovery.sql").read_text()+"\n"+(root/"room_history.sql").read_text()+"\n"+(root/"weather_shadow.sql").read_text()+"\n"+(root/"shadow_forecasts.sql").read_text()+"\n"+(root/"core_trace_archive.sql").read_text()+"\n"+(root/"operation_power.sql").read_text()+"\n"+(root/"thermal_calibration.sql").read_text()+"\n"+(root/"garage_climate.sql").read_text()).split(";"):
                    if statement.strip():c.execute(statement)
            c.execute("""CREATE TABLE ems_gpt_core_temperature_15 (
                entity_id VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                slot_start_utc DATETIME(6) NOT NULL, temperature_c DOUBLE NOT NULL,
                source VARCHAR(48) NOT NULL, recorded_at_utc DATETIME(6) NOT NULL,
                PRIMARY KEY(entity_id,slot_start_utc),INDEX ix_temperature_utc(slot_start_utc)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""")
            c.execute("""CREATE TABLE ems_gpt_core_temperature_source_history (
                effective_from_utc DATETIME(6) PRIMARY KEY,
                effective_until_utc DATETIME(6) NULL,
                room_entity_id VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                outdoor_entity_id VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
                recorded_at_utc DATETIME(6) NOT NULL, source VARCHAR(48) NOT NULL,
                evidence VARCHAR(255) NOT NULL
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""")
            spec=(root/"grants.example.sql").read_text().replace("REPLACE_APP_HOST","%").replace(
               "REPLACE_STRONG_PASSWORD",app_password).replace("ON ems_gpt.","ON ems_gpt_hp_ci.")
            for statement in spec.split(";"):
                if statement.strip():c.execute(statement)
            shared_spec=(root/"shared_temperature_grants.example.sql").read_text().replace(
                "REPLACE_APP_HOST","%").replace("ON ems_gpt.","ON ems_gpt_hp_ci.")
            for statement in shared_spec.split(";"):
                if statement.strip():c.execute(statement)
            replay_spec=(root/"core_trace_archive_grants.example.sql").read_text().replace(
                "REPLACE_APP_HOST","%").replace("ON ems_gpt.","ON ems_gpt_hp_ci.")
            for statement in replay_spec.split(";"):
                if statement.strip():c.execute(statement)
            thermal_spec=(root/"thermal_calibration_grants.example.sql").read_text().replace(
                "REPLACE_APP_HOST","%").replace("ON ems_gpt.","ON ems_gpt_hp_ci.")
            for statement in thermal_spec.split(";"):
                if statement.strip():c.execute(statement)
            garage_spec=(root/"garage_climate_grants.example.sql").read_text().replace(
                "REPLACE_APP_HOST","%").replace("ON ems_gpt.","ON ems_gpt_hp_ci.")
            for statement in garage_spec.split(";"):
                if statement.strip():c.execute(statement)
        cls.store=Store(DBConfig("127.0.0.1",3306,"ems_gpt_hp_ci","ems_gpt_hp_app",app_password,True))

    @classmethod
    def tearDownClass(cls):
        cls.admin.close()

    def test_garage_archive_scope_and_permissions(self):
        from ems_gpt_hp.garage_worker import GarageSettings, GarageStore, Q
        t=START+timedelta(days=102)
        settings=GarageSettings(True,"sensor.test_garage_temperature","sensor.test_garage_humidity",t)
        a=GarageStore(self.store.connection,settings)
        self.assertEqual(a.append([(t,"temperature",17.),(t,"humidity",0.)],t+Q),2)
        self.assertEqual(a.append([(t,"temperature",23.)],t+Q),0)
        self.assertEqual(a.read(t-Q,t+Q),{t:{"temperature":17.,"humidity":0.}})
        other=GarageStore(self.store.connection,GarageSettings(True,settings.temperature_entity,settings.humidity_entity,t+Q))
        self.assertEqual(other.read(t,t+2*Q),{})
        with self.assertRaises(ValueError):other.append([(t,"temperature",22.)],t+2*Q)
        for sql in ("UPDATE ems_gpt_hp_garage_climate_15 SET value_num=23",
                    "DELETE FROM ems_gpt_hp_garage_climate_15",
                    "ALTER TABLE ems_gpt_hp_garage_climate_15 ADD COLUMN forbidden INT"):
            with self.assertRaises(self.pymysql.MySQLError):
                with self.store.connection() as conn,conn.cursor() as cur:cur.execute(sql)

    def test_operation_energy_archive_insert_only(self):
        from ems_gpt_hp.operation_power import OperationArchive, CHANNELS, SOURCES, HOUR, Q
        a=OperationArchive(self.store.connection)
        t=START.replace(minute=0,second=0,microsecond=0)
        e,h=list(CHANNELS.values())[:2]
        records=[(e,60,t,1.25,SOURCES[60]),(h,60,t,3.75,SOURCES[60]),(e,15,t,0,SOURCES[15])]
        self.assertEqual(a.store(records,{},t+HOUR),3)
        self.assertEqual(a.store(records,{},t+HOUR),0)
        self.assertEqual(a.hourly(t,t+HOUR)[0]["dhw_thermal_kwh"],3.75)
        self.assertEqual(a.read(t,t+Q,15)[(e,t)],0)
        self.assertIsNone(a.hourly(t,t+HOUR)[0]["cool_thermal_kwh"])
        for sql in ("UPDATE ems_gpt_hp_operation_energy SET energy_kwh=0",
                    "DELETE FROM ems_gpt_hp_operation_energy"):
            with self.assertRaises(self.pymysql.MySQLError):
                with self.store.connection() as conn,conn.cursor() as cur:cur.execute(sql)

    def _delete_test_samples(self,start,end):
        with self.admin.cursor() as cur:cur.execute("DELETE FROM ems_gpt_hp_samples WHERE minute_start_utc >=%s AND minute_start_utc <%s",(start.replace(tzinfo=None),end.replace(tzinfo=None)))

    def test_thermal_archive_and_circuit_permissions(self):
        from ems_gpt_hp.thermal_worker import ThermalStore
        from ems_gpt_hp.thermal_calibration import evaluate, FireplaceSettings, FIREPLACE_CONTRACT
        a=ThermalStore(self.store.connection);t=START+timedelta(days=100);q=timedelta(minutes=15);site='a'*64
        rows={t:(0.,900,'b'*64),t+q:(120.,900,'c'*64)}
        self.assertEqual(a.append_radiation(site,rows,t+2*q),2)
        self.assertEqual(a.append_radiation(site,{t:(80.,900,'d'*64)},t+2*q),0)
        self.assertEqual(a.radiation(site,t,t+2*q),rows)
        report=evaluate([],{},t+q,40)
        ident=a.append_run(site,report,t+2*q)
        self.assertEqual(a.append_run(site,report,t+3*q),ident)
        self.assertEqual(a.latest(site)['status'],'INSUFFICIENT_HISTORY')
        self.assertIsNone(a.latest(site,accepted=True))
        from test_thermal_calibration import series
        raw,rad,end=series()
        accepted=evaluate(raw,rad,end,40)
        self.assertTrue(accepted['accepted'])
        prior=a.append_run(site,accepted,t+3*q)
        later=evaluate([],{},t+2*q,40)
        a.append_run(site,later,t+4*q)
        self.assertFalse(a.latest(site)['accepted'])
        self.assertEqual(a.latest(site,accepted=True)['run_id'],prior)
        fireplace=evaluate([],{},t+q,40,fireplace=FireplaceSettings(enabled=True))
        fire_id=a.append_run(site,fireplace,t+5*q)
        self.assertNotEqual(fire_id,ident)
        self.assertEqual(a.latest(site,contract=FIREPLACE_CONTRACT)["run_id"],fire_id)
        self.assertIsNone(a.latest(site,accepted=True,contract=FIREPLACE_CONTRACT))
        self.assertEqual(a.latest(site,accepted=True)["run_id"],prior)
        # Exactly 15 real live minutes, half ROOM and half TANK, not missing
        # values. A second partial quarter cannot masquerade as complete.
        self.addCleanup(self._delete_test_samples,t,t+2*q)
        for i,row in enumerate(minutes(t)):
            if i>=7:row['threeway_valve_state']='TANK'
            self.store.add_sample(row)
        self.store.add_sample(minutes(t+q,n=1)[0])
        p=a.minute_circuit(t,t+2*q)
        self.assertEqual(set(p),{t});self.assertAlmostEqual(p[t],.06977*12*4*7/15)
        for sql in ('UPDATE ems_gpt_hp_thermal_radiation_15 SET irradiance_w_m2=77',
                    'DELETE FROM ems_gpt_hp_thermal_runs',
                    'CREATE TABLE ems_gpt_hp_thermal_forbidden (id INT)'):
            with self.assertRaises(self.pymysql.MySQLError):
                with self.store.connection() as conn,conn.cursor() as cur:cur.execute(sql)

    def test_end_to_end_and_permission_isolation(self):
        s=self.store
        self.assertTrue(s.check_schema())
        rows=minutes()
        for row in rows[:-1]:s.add_sample(row)
        # A quarter boundary can arrive while the final minute is in flight.
        self.assertEqual(s.materialize(START+timedelta(minutes=15),TZ,
            finalized_through=START+timedelta(minutes=14))["processed"],0)
        s.add_sample(rows[-1])
        s.add_sample({**minutes(n=1)[0],"electric":9.0})
        r=s.materialize(START+timedelta(minutes=30),TZ)
        self.assertEqual(r,{"processed":2,"caught_up":True})
        self.assertEqual(s.materialize(START+timedelta(minutes=30),TZ)["processed"],0)
        data=s.quarters(START+timedelta(minutes=30),1)
        self.assertEqual(len(data),2)
        self.assertEqual(data[0]["core_slot_id"],"core-quarter-test")
        self.assertAlmostEqual(data[0]["co_electric_kwh"],.3)
        self.assertEqual(data[1]["quality_status"],"MISSING")
        self.assertIsNone(data[1]["co_electric_kwh"])
        continuity=s.continuity(START+timedelta(minutes=31))
        self.assertEqual(continuity["written_minutes"],15)
        self.assertEqual(continuity["missing_minutes"],45)
        self.assertEqual(continuity["invalid_co_minutes"],0)
        self.assertEqual(continuity["latest_minute_utc"],(START+timedelta(minutes=14)).replace(tzinfo=None))
        h=s.hourly(START+timedelta(hours=1),2)[0]
        self.assertEqual(h["expected_slots"],4)
        self.assertIsNone(h["co_electric_kwh"])
        self.assertAlmostEqual(h["known_co_electric_kwh"],.3)
        d=s.overview(TZ,START+timedelta(minutes=30))
        self.assertEqual(d["today"]["expected_slots"],96)
        self.assertEqual(d["coverage_40d"]["n"],2)
        # Import using precisely the DBA-generated SQL, twice. Runtime must
        # prefer a reliable full live quarter, historical hour for partial live.
        from test_history_seed import fixture,build
        from ems_gpt_hp.history_seed import write_sql,QUARTER_SOURCE,HOUR_SOURCE
        import tempfile
        q,h=build(*fixture())
        with tempfile.TemporaryDirectory() as tmp:
            seed=Path(tmp)/"seed.sql";write_sql(seed,q,h)
            sql="\n".join(line for line in seed.read_text().splitlines() if not line.startswith("--"))
            with self.admin.cursor() as c:
                for _ in range(2):
                    for statement in sql.split(";"):
                        if statement.strip():c.execute(statement)
                for table in ("ems_gpt_hp_history_15","ems_gpt_hp_history_hourly"):
                    c.execute("SELECT COUNT(*) FROM "+table)
                    self.assertEqual(c.fetchone()[0],1)
        self.assertEqual(s.quarters(START+timedelta(minutes=30),1)[0]["source"],"HA_MINUTE_SNAPSHOT")
        self.assertEqual(s.hourly(START+timedelta(hours=1),2)[0]["source"],HOUR_SOURCE)
        self.assertEqual(s.overview(TZ,START+timedelta(hours=1))["seed_history"],{"quarters":1,"hours":1})
        for statement in ("DELETE FROM ems_gpt_hp_history_15",
                          "UPDATE ems_gpt_hp_history_hourly SET co_electric_kwh=0"):
            with self.assertRaises(self.pymysql.MySQLError):
                with s.connection() as conn,conn.cursor() as cur:cur.execute(statement)
        # A partial immutable seed must remain recoverable into the sidecar table.
        from ems_gpt_hp.recorder_recovery import recover_rows
        target=START+timedelta(minutes=15)
        with self.admin.cursor() as c:
            c.execute("INSERT INTO ems_gpt_hp_history_15 (slot_start_utc,mode,source,imported_at_utc) VALUES (%s,%s,%s,%s)",
                      (target.replace(tzinfo=None),"UNKNOWN",QUARTER_SOURCE,(target+timedelta(hours=1)).replace(tzinfo=None)))
        self.assertIn(target,s.recovery_targets(START,START+timedelta(hours=1))[START]["quarters"])
        qnew,_=recover_rows(*fixture(12),START,{"quarters":{target},"hour":False},START+timedelta(hours=2))
        _,hnew=recover_rows(*fixture(12),START,{"quarters":set(),"hour":True},START+timedelta(hours=2))
        self.assertEqual(s.insert_recovered_history(qnew,[]),{"quarters":1,"hours":0})
        self.assertEqual(s.insert_recovered_history(qnew,[]),{"quarters":0,"hours":0})
        recovered=s.quarters(START+timedelta(minutes=30),1)[1]
        self.assertEqual(recovered["source"],QUARTER_SOURCE)
        self.assertIsNotNone(recovered["electric"])
        from ems_gpt_hp.forecast_inputs import normalize, A_MODEL_KIND
        q=s.forecast_quarters(START+timedelta(minutes=30),1)
        self.assertAlmostEqual(normalize(q[0]).quarter.electric_kw,1.2)
        self.assertEqual(normalize(q[1]).quarter.electric_kw,recovered["electric"])
        self.assertEqual(s.continuity(START+timedelta(minutes=31))["missing_minutes"],45)
        # Native hourly append in a different isolated test window.
        later=START+timedelta(hours=1)
        self.assertEqual(s.insert_recovered_history([], [dict(hnew[0],hour_start_utc=later)]),{"quarters":0,"hours":1})
        self.assertEqual(s.insert_recovered_history([], [dict(hnew[0],hour_start_utc=later)]),{"quarters":0,"hours":0})
        from ems_gpt_hp.hybrid import MIN_COVERAGE,MIN_TRAIN,MIN_TEST
        model=dict(model="KIT-WC07K3E5",minimums=[-5,25,1],maximums=[5,40,6],
             center=[0,32,3],scale=[2,2,1],coefficients=[0,0,0],intercept=0,
             trained_until_utc=START.isoformat(),validated_through_utc=(START+timedelta(minutes=15)).isoformat(),
             validation=dict(status="RESEARCH_ACCEPTED",coverage=MIN_COVERAGE,train_points=MIN_TRAIN,
                 common_test_points=MIN_TEST,hybrid=dict(mae_kw=.1)))
        run=dict(status="RESEARCH_COMPLETE",training_slots=672,hybrid=dict(status="RESEARCH_ACCEPTED",model_parameters=model))
        s.record_learning(run,START,START+timedelta(minutes=30),START,START+timedelta(minutes=30))
        s.record_learning(dict(status="INSUFFICIENT_HISTORY"),START,START+timedelta(minutes=31),None,None)
        self.assertEqual(s.latest_run()["status"],"INSUFFICIENT_HISTORY")
        self.assertEqual(s.overview(TZ,START)["latest_model"]["status"],"RESEARCH_ACCEPTED")
        s.record_forecast({"status":"INSUFFICIENT_HISTORY","steps":[]},START)
        self.assertEqual(s.forecast_view()["steps"],[])
        origin=START+timedelta(hours=1)
        s.record_forecast({"status":"RESEARCH_COMPLETE","steps":[{"start_utc":(origin+timedelta(minutes=15*i)).isoformat(),
             "candidate_kwh":0.25,"core_proxy_kwh":None,"persistence_24h_mean_kwh":.225} for i in range(192)]},origin)
        self.assertEqual(len(s.forecast_view()["steps"]),192)
        self.assertEqual(s.forecast_view()["resolution_minutes"],15)
        self.assertEqual(s.forecast_view()["batch"]["model_kind"],A_MODEL_KIND)
        for statement in ("UPDATE ems_gpt_hp_schedule SET sentinel=0",
                          "UPDATE ems_gpt_core_slot_calendar SET slot_id='changed'",
                          "DELETE FROM ems_gpt_hp_samples","CREATE TABLE forbidden (id INT)",
                          "UPDATE ems_gpt_hp_models SET status='changed'"):
            with self.assertRaises(self.pymysql.MySQLError):
                with s.connection() as conn,conn.cursor() as cur:cur.execute(statement)
        with self.admin.cursor() as cur:
            cur.execute("SELECT sentinel FROM ems_gpt_hp_schedule WHERE id=1")
            self.assertEqual(cur.fetchone()[0],123)

    def test_weather_archive_atomic_causal_and_insert_only(self):
        import base64
        from dataclasses import replace
        from ems_gpt_hp.weather_shadow import WeatherStore
        from test_weather_shadow import START as WSTART, SETTINGS, snapshot
        from ems_gpt_hp.weather_shadow import SLOT, SLOTS
        s=WeatherStore(self.store.config)
        a=snapshot(WSTART);b=snapshot(WSTART+SLOT,delta=2)
        self.assertEqual(s.summary(SETTINGS),(0,None))
        self.assertTrue(s.append(a));self.assertFalse(s.append(a))
        # Later weather may never be used for earlier origin; no mixed snapshots.
        self.assertTrue(s.append(b))
        n,latest=s.summary(SETTINGS);self.assertEqual(n,2)
        self.assertEqual(latest["snapshot_id"],b.id)
        self.assertIsNone(latest["model_run_at_utc"]);self.assertIsNone(latest["provider_issued_at_utc"])
        first,rows=s.select_as_of(SETTINGS,WSTART)
        self.assertEqual(first["snapshot_id"],a.id);self.assertEqual(len(rows),192)
        self.assertEqual(s.select_as_of(SETTINGS,WSTART+SLOT)[0]["snapshot_id"],b.id)
        self.assertEqual(s.select_as_of(SETTINGS,WSTART+SLOT,snapshot_id=a.id)[0]["snapshot_id"],a.id)
        self.assertIsNone(s.select_as_of(SETTINGS,WSTART,decision_at=WSTART))
        self.assertIsNone(s.select_as_of(SETTINGS,WSTART,snapshot_id="0"*64))
        self.assertIsNone(s.select_as_of(SETTINGS,WSTART-SLOT))
        self.assertIsNone(s.select_as_of(SETTINGS,WSTART+timedelta(hours=13)))
        self.assertIsNone(s.select_as_of(replace(SETTINGS,latitude=52.4),WSTART))
        export=s.snapshot(a.id);self.assertEqual(base64.b64decode(export["raw_response_base64"]),a.raw)
        self.assertEqual(len(export["slots"]),SLOTS)
        # Conflicting same receipt cannot silently replace a previous vintage.
        with self.assertRaises(self.pymysql.MySQLError):s.append(snapshot(WSTART,delta=5))
        # Force invalid last row to verify the whole batch rolls back atomically.
        bad=snapshot(WSTART+2*SLOT)
        bad=replace(bad,rows=bad.rows[:-1]+((bad.rows[-1][0],1000,80,0,1),))
        with self.assertRaises(self.pymysql.MySQLError):s.append(bad)
        self.assertIsNone(s.snapshot(bad.id));self.assertEqual(s.summary(SETTINGS)[0],2)
        for table in ("ems_gpt_hp_weather_batches","ems_gpt_hp_weather_slots"):
            for stmt in (f"UPDATE {table} SET snapshot_id=snapshot_id", f"DELETE FROM {table}",
                         f"REPLACE INTO {table} SELECT * FROM {table}", f"ALTER TABLE {table} ADD forbidden INT"):
                with self.assertRaises(self.pymysql.MySQLError):
                    with s.connection() as conn,conn.cursor() as cur:cur.execute(stmt)

    def test_model_shadow_append_only_and_exact_forecast_identity(self):
        from ems_gpt_hp.model_shadow import ShadowStore, TABLE
        from ems_gpt_hp.energy_forecast import CHANNELS as ENERGY_CHANNELS, CONTRACT as ENERGY_CONTRACT
        from ems_gpt_hp.forecast_inputs import A_MODEL_KIND, INPUT_CONTRACT
        from ems_gpt_hp.modulation_research import MODEL_KIND as C_PLUS_MODEL_KIND
        from ems_gpt_hp.weather_shadow import WeatherSettings, dump
        from hashlib import sha256
        import uuid
        s=ShadowStore(self.store.config)
        origin=START+timedelta(days=20)
        batch={"forecast_id":str(uuid.uuid4()),"issued_at_utc":origin}
        decision=origin+timedelta(minutes=1)
        finish=decision+timedelta(seconds=5)
        site=WeatherSettings().site_key
        report={"status":"UNAVAILABLE","reason":"INSUFFICIENT_14D_HISTORY","steps":[
            {"start_utc":(origin+i*timedelta(minutes=15)).isoformat(),"a_kwh":None,"weather_kwh":None}
            for i in range(192)]}
        self.assertTrue(s.append(batch,decision,finish,site,report))
        self.assertFalse(s.append(batch,decision,finish,site,dict(report,reason="DIFFERENT")))
        saved=s.latest(site)
        self.assertEqual(saved["report"]["reason"],report["reason"])
        self.assertEqual(saved["metadata"]["forecast_id"],batch["forecast_id"])
        self.assertEqual(s.decisions(site,origin+timedelta(hours=1))[origin],(decision,None))
        self.assertEqual(len(saved["report"]["steps"]),192)
        self.assertIsNone(s.first_origin(site)) # old payload is not this regime
        new_origin=origin+timedelta(hours=6)
        steps=[{"start_utc":(new_origin+i*timedelta(minutes=15)).isoformat(),
                "candidate_kwh":.2,"core_proxy_kwh":None,"persistence_24h_mean_kwh":.2} for i in range(192)]
        fid=s.record_forecast({"status":"RESEARCH_COMPLETE","steps":steps},new_origin)
        new_batch={"forecast_id":fid,"issued_at_utc":new_origin}
        report2=dict(report,status="RESEARCH_FORECAST",reason=None,
                     input_contract=INPUT_CONTRACT,a_model_kind=A_MODEL_KIND,
                     c_plus_model_kind=C_PLUS_MODEL_KIND,c_plus_status="RESEARCH_PARTIAL",
                     steps=[dict(step,a_kwh=.2,weather_kwh=.24,weather_defrost_kwh=.25,
                                 c_plus_kwh=.23 if i==0 else None,
                                 c_plus_c_matched_kwh=.25 if i==0 else None)
                            for i,step in enumerate(steps)])
        energy={"contract":ENERGY_CONTRACT,"origin_utc":new_origin.isoformat(),
                "channels":{key:[.25]*192 for key in ENERGY_CHANNELS}}
        report2.update(energy_forecast=energy,energy_forecast_sha256=sha256(dump(energy).encode()).hexdigest())
        self.assertTrue(s.append(new_batch,new_origin+timedelta(minutes=1),
                                new_origin+timedelta(minutes=2),site,report2))
        energy_rows=s.execution_energy_forecasts(site,new_origin,new_origin+timedelta(days=7))
        self.assertNotIn(new_origin,energy_rows)
        self.assertEqual(len(energy_rows),191)
        self.assertEqual(energy_rows[new_origin+timedelta(minutes=15)],dict.fromkeys(ENERGY_CHANNELS,.25))
        self.assertEqual(s.first_origin(site),new_origin)
        latest=s.latest(site)
        self.assertEqual(latest["report"]["c_plus_model_kind"],C_PLUS_MODEL_KIND)
        self.assertEqual(latest["report"]["steps"][0]["c_plus_kwh"],.23)
        self.assertFalse(s.append(new_batch,new_origin+timedelta(minutes=1),
                                 new_origin+timedelta(minutes=2),site,dict(report2,c_plus_status="CHANGED")))
        self.assertEqual(s.latest(site)["report"]["c_plus_status"],"RESEARCH_PARTIAL")
        self.assertEqual(s.eligible_origins(new_origin+timedelta(days=2),origin),{new_origin})
        batches=s.batches(site,new_origin+timedelta(hours=1))
        self.assertEqual(next(batches)[0],origin)
        t,body=next(batches)
        self.assertEqual(t,new_origin);self.assertEqual(body["c_plus_status"],"RESEARCH_PARTIAL")
        self.assertEqual(list(batches),[])

        for stmt in (f"UPDATE {TABLE} SET status='x'",f"DELETE FROM {TABLE}",
                     f"REPLACE INTO {TABLE} SELECT * FROM {TABLE}",f"ALTER TABLE {TABLE} ADD forbidden INT"):
            with self.assertRaises(self.pymysql.MySQLError):
                with s.connection() as conn,conn.cursor() as cur:cur.execute(stmt)

    def test_outbox_recovers_from_real_table_lock(self):
        """Use ONLY the isolated CI DB. A blocked INSERT must not stall HA capture."""
        import tempfile
        import threading
        from dataclasses import replace
        from ems_gpt_hp.learning_app import Collector, SQLWriter, Status
        from ems_gpt_hp.learning_spool import FileSpool
        from test_learning_app import options, states

        start=START+timedelta(minutes=30)
        opts=replace(options(),database=self.store.config)
        with tempfile.TemporaryDirectory() as tmp:
            spool=FileSpool(tmp);status=Status(spool);stop=threading.Event()
            clock=[start]
            c=Collector(opts,spool,status,stop,token="test",state_reader=lambda *_:states(clock[0]),clock=lambda:clock[0])
            writer=SQLWriter(opts,self.store,spool,status,stop,clock=lambda:clock[0])
            writer.tick() # validate schema before the simulated backup lock
            c.tick()
            entered=threading.Event()
            real_add=self.store.add_sample
            def locked_add(row):
                entered.set();return real_add(row)
            # Session-scoped write lock: this CI MariaDB is isolated and disposable.
            with self.admin.cursor() as cur:
                cur.execute("LOCK TABLES ems_gpt_hp_samples WRITE")
                self.store.add_sample=locked_add
                thread=threading.Thread(target=writer.tick)
                thread.start()
                try:
                    self.assertTrue(entered.wait(2))
                    for i in range(1,15):
                        clock[0]=start+timedelta(minutes=i);c.tick()
                    self.assertEqual(spool.view()["pending_samples"],15)
                    self.assertIsNone(status.get()["finalized_minute_utc"])
                    self.assertEqual(status.get()["missed_minutes"],0)
                finally:
                    cur.execute("UNLOCK TABLES");thread.join(25)
                    self.store.add_sample=real_add
            self.assertFalse(thread.is_alive())
            # A transient SQL timeout is also legal; resume from persisted queue.
            writer.tick()
            self.assertEqual(spool.view()["pending_samples"],0)
            self.assertEqual(status.get()["finalized_minute_utc"],clock[0].isoformat())
            # Materialize only after the actual commit boundary; no fabricated rows.
            self.store.materialize(start+timedelta(minutes=15),TZ,
                finalized_through=start+timedelta(minutes=15))
            with self.store.connection() as conn,conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS n FROM ems_gpt_hp_samples WHERE minute_start_utc >=%s AND minute_start_utc <%s",
                            (start.replace(tzinfo=None),(start+timedelta(minutes=15)).replace(tzinfo=None)))
                self.assertEqual(cur.fetchone()['n'],15)
                cur.execute("SELECT sample_count,co_electric_kwh FROM ems_gpt_hp_slot_15 WHERE slot_start_utc=%s",(start.replace(tzinfo=None),))
                row=cur.fetchone();self.assertEqual(row['sample_count'],15);self.assertAlmostEqual(row['co_electric_kwh'],.3)

    def test_room_only_recovery_preserves_originals_and_grants(self):
        from ems_gpt_hp.learning_store import ROOM_SOURCES
        from ems_gpt_hp.learning_data import aggregate_slot
        from ems_gpt_hp.history_seed import LIVE_SOURCE
        from test_learning_app import MAPPING
        from test_room_recovery import sample
        from ems_gpt_hp.learning_store import _insert
        # A separate closed hour avoids depending on ordering of other tests.
        start=START+timedelta(days=2);q=start+timedelta(minutes=15)
        s=Store(self.store.config,MAPPING["room"])
        live=aggregate_slot(minutes(),START)
        live.update(slot_start_utc=q,room=None,updated_at_utc=q+timedelta(minutes=15))
        with s.connection() as conn,conn.cursor() as cur:
            _insert(cur,"slot_15",live,upsert=True)
        self.assertIn(q,s.room_recovery_targets(start,start+timedelta(hours=1))[start]["quarters"])
        row=sample(period_start_utc=q,imported_at_utc=start+timedelta(hours=2))
        self.assertEqual(s.insert_room_history([row]),{"quarters":1,"hours":0})
        self.assertEqual(s.insert_room_history([dict(row,room_c=24)]),{"quarters":0,"hours":0})
        result=s.quarters(start+timedelta(hours=1),1)
        recovered=next(r for r in result if r["slot_start_utc"]==q.replace(tzinfo=None))
        self.assertEqual(recovered["room"],21.8)
        self.assertEqual(recovered["room_source"],ROOM_SOURCES[15])
        self.assertEqual(recovered["source"],LIVE_SOURCE)
        self.assertAlmostEqual(recovered["co_electric_kwh"],live["co_electric_kwh"])
        self.assertEqual(recovered["sample_count"],15)
        self.assertNotIn(q,s.room_recovery_targets(start,start+timedelta(hours=1))[start]["quarters"])
        other=Store(self.store.config,"sensor.other_room")
        self.assertIsNone(next(r for r in other.quarters(start+timedelta(hours=1),1) if r["slot_start_utc"]==q.replace(tzinfo=None))["room"])
        with s.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT room,co_electric_kwh,sample_count FROM ems_gpt_hp_slot_15 WHERE slot_start_utc=%s",(q.replace(tzinfo=None),))
            orig=cur.fetchone()
            self.assertIsNone(orig["room"]);self.assertEqual(orig["sample_count"],15)
            self.assertAlmostEqual(orig["co_electric_kwh"],live["co_electric_kwh"])
        for stmt in ("UPDATE ems_gpt_hp_room_history SET room_c=20","DELETE FROM ems_gpt_hp_room_history"):
            with self.assertRaises(self.pymysql.MySQLError):
                with s.connection() as conn,conn.cursor() as cur:cur.execute(stmt)

    def test_flag_bridge_provenance_with_existing_limited_grants(self):
        from test_history_seed import fixture
        from ems_gpt_hp.recorder_recovery import recover_rows
        from ems_gpt_hp.history_seed import FLAG_BRIDGED_SOURCE
        from ems_gpt_hp.telemetry import EVENT_KEYS
        from test_learning_app import FVALUES
        data,events=fixture(12)
        a=int(START.timestamp()*1000)
        for key in EVENT_KEYS:
            events[key].extend([[a+420000,"unknown"],[a+420800,FVALUES[key]]])
        q,_=recover_rows(data,events,START,{"quarters":{START},"hour":False},START+timedelta(hours=2))
        self.assertEqual(q[0]["source"],FLAG_BRIDGED_SOURCE)
        base=START+timedelta(days=4)
        q[0]["slot_start_utc"]=base;q[0]["imported_at_utc"]=base+timedelta(hours=1)
        s=self.store
        self.assertEqual(s.insert_recovered_history(q,[]),{"quarters":1,"hours":0})
        self.assertEqual(s.insert_recovered_history(q,[]),{"quarters":0,"hours":0})
        report=s.quarters(base+timedelta(minutes=15),1)
        self.assertEqual(report[-1]["source"],FLAG_BRIDGED_SOURCE)
        self.assertEqual(s.seed_counts(base+timedelta(hours=1),1)["quarters"],1)
        self.assertEqual(s.overview(TZ,base+timedelta(hours=1))["flag_bridged_quarters_40d"],1)
        self.assertEqual(s.continuity(base+timedelta(hours=1,minutes=1))["written_minutes"],0)
        self.assertNotIn(base,s.recovery_targets(base,base+timedelta(hours=1))[base]["quarters"])

    def test_core_trace_archive_exact_append_only_permissions(self):
        from ems_gpt_hp.core_replay_archive import ReplayArchive,TABLE,SOURCE
        from test_core_replay_archive import fixture,raw
        from unittest.mock import patch
        from uuid import uuid4
        import hashlib
        a,b,rejected,large=[str(uuid4()) for _ in range(4)]
        run=str(uuid4())
        from test_core_published_rows import rows_fixture
        from ems_gpt_hp.core_published_rows import row_digest
        p=rows_fixture();p.update(attempt_id=a,run_id=run);p["result"]["run_id"]=run
        p["publication_evidence"]["run_id"]=run;p["published_flow_rows"]["run_id"]=run;p["published_flow_rows"]["rows_sha256"]=row_digest(p["published_flow_rows"]);p["note"]="Dane syntetyczne: żółć"
        payload=raw(p)
        plan_created=START.replace(tzinfo=None)
        with self.admin.cursor() as c:
            for aid,body,status in [(a,payload,"PUBLISHED"),(b,b"not json","PUBLISHED"),
                    (rejected,raw(fixture(8,rejected,run)),"REJECTED"),(large,b"x"*150000,"PUBLISHED")]:
                c.execute(f"INSERT INTO {SOURCE} (attempt_id,run_id,created_at,status,trace_json,ungranted_sentinel) VALUES (%s,%s,%s,%s,%s,%s)",
                          (aid,run,plan_created,status,body.decode(),"private-test"))
        archive=ReplayArchive(self.store.config)
        # Lower the safety cap for this test, without changing SQL DDL.
        with patch("ems_gpt_hp.core_replay_archive.MAX_RAW_BYTES",100000):
            self.assertEqual(set(archive.pending()),{a,b})
            self.assertEqual(archive.summary()["oversized_pending"],1)
            self.assertEqual(archive.capture(a,lambda:START),"ARCHIVED")
            self.assertEqual(archive.capture(a,lambda:START+timedelta(hours=1)),"ALREADY_ARCHIVED")
            self.assertEqual(archive.capture(b,lambda:START),"ARCHIVED")
            self.assertEqual(archive.capture(rejected,lambda:START),"SOURCE_UNAVAILABLE")
            self.assertEqual(archive.capture(large,lambda:START),"SOURCE_UNAVAILABLE")
            self.assertEqual(archive.read_verified(a),payload)
            self.assertEqual(archive.read_verified(b),b"not json")
            self.assertEqual(archive.summary()["archived"],2)
            self.assertEqual(archive.summary()["inputs_present"],1)
            self.assertEqual(archive.summary()["pending"],1)
            self.assertEqual(archive.summary()["oversized_pending"],1)
            self.assertEqual(archive.pending(),[])
            upper,count=archive.audit_window()
            self.assertEqual(count,2)
            first=archive.audit_page(upper,None,1)
            second=archive.audit_page(upper,first[0][0],1)
            self.assertEqual({first[0][1],second[0][1]},{a,b})
            self.assertEqual(archive.audit_page(upper,second[0][0],1),[])
            self.assertEqual(archive.audit_latest(),second[0])
            from ems_gpt_hp.core_trace_audit import audit_trace
            self.assertEqual(audit_trace(archive.read_verified(a),a,run)["publication"],"LINKED_CHECKS_PASSED")
            self.assertEqual(audit_trace(archive.read_verified(a),a,run)["flow_rows"],"MATCH")

            with archive.connection() as conn,conn.cursor() as cur:
                cur.execute(f"SELECT raw_sha256,archived_at_utc,source_created_at FROM {TABLE} WHERE attempt_id=%s",(a,))
                saved=cur.fetchone()
            self.assertEqual(saved["raw_sha256"],hashlib.sha256(payload).hexdigest())
            self.assertEqual(saved["archived_at_utc"],START.replace(tzinfo=None))
            self.assertEqual(saved["source_created_at"],plan_created)
            for stmt in (f"UPDATE {SOURCE} SET status='x'",f"DELETE FROM {SOURCE}",
                         f"SELECT ungranted_sentinel FROM {SOURCE}",f"SELECT * FROM {SOURCE}",
                         f"UPDATE {TABLE} SET reason='x'",f"DELETE FROM {TABLE}",
                         f"REPLACE INTO {TABLE} SELECT * FROM {TABLE}",f"ALTER TABLE {TABLE} ADD forbidden INT"):
                with self.subTest(stmt=stmt),self.assertRaises(self.pymysql.MySQLError):
                    with archive.connection() as conn,conn.cursor() as cur:cur.execute(stmt)
            # DBA-only retention in disposable CI database, not an app action.
            with self.admin.cursor() as c:c.execute(f"DELETE FROM {SOURCE} WHERE attempt_id=%s",(a,))
            self.assertEqual(archive.read_verified(a),payload)

    def test_causal_source_registry_sql_and_permissions(self):
        from ems_gpt_hp.history_seed import QUARTER_SOURCE
        from ems_gpt_hp.shared_temperature import SOURCE
        from ems_gpt_hp.learning_data import sqltime
        from ems_gpt_hp.forecast_inputs import normalize
        t=START.replace(minute=0,second=0,microsecond=0)+timedelta(days=120)
        q=timedelta(minutes=15);change=t+4*q
        room,old,new="sensor.causal_room","sensor.causal_old","sensor.causal_new"
        start=sqltime(t)
        with self.admin.cursor() as c:
            c.execute("INSERT INTO ems_gpt_core_temperature_source_history VALUES (%s,%s,%s,%s,%s,%s,%s)",
                      (start,sqltime(change),room,old,sqltime(change),"AUDITED_CONFIG_V1","CI dated config"))
            c.execute("INSERT INTO ems_gpt_core_temperature_source_history VALUES (%s,NULL,%s,%s,%s,%s,%s)",
                      (sqltime(change),room,new,sqltime(change),"CONFIG_OBSERVED_V1","CI observation"))
            for eid,value,stamp in ((old,-2.,t+q),(new,-4.,change)):
                c.execute("INSERT INTO ems_gpt_core_temperature_15 VALUES (%s,%s,%s,%s,%s)",
                          (eid,start,value,SOURCE,sqltime(stamp)))
            for table,stamp,value in (("ems_gpt_hp_history_15",t+q,2.),("ems_gpt_hp_history_15_recovery",change,3.)):
                c.execute("INSERT INTO "+table+" (slot_start_utc,electric,mode,source,imported_at_utc) VALUES (%s,%s,%s,%s,%s)",
                          (start,value,"HEAT",QUARTER_SOURCE,sqltime(stamp)))
        try:
            s=Store(self.store.config,room,t,new)
            history=s.causal_forecast_history(t+8*q,1)
            rows,meta=history.rows(t+q+timedelta(minutes=2))
            row=next(r for r in rows if sqltime(r["slot_start_utc"])==start)
            self.assertEqual(normalize(row).quarter.outdoor_c,-2.)
            self.assertEqual(normalize(row).quarter.electric_kw,2.)
            self.assertEqual(meta["outdoor_entity_id"],old)
            rows,meta=history.rows(change+q)
            row=next(r for r in rows if sqltime(r["slot_start_utc"])==start)
            self.assertEqual(normalize(row).quarter.outdoor_c,-4.)
            self.assertEqual(meta["outdoor_entity_id"],new)
            thermal=s.quarters(t+8*q,1,historical_temperature=True)
            row=next(r for r in thermal if sqltime(r["slot_start_utc"])==start)
            self.assertEqual(row["outdoor"],-2.)
            self.assertEqual(row["outdoor_entity_id"],old)
            current=s.quarters(t+8*q,1)
            row=next(r for r in current if sqltime(r["slot_start_utc"])==start)
            self.assertEqual(row["outdoor"],-4.)
            for sql in ("UPDATE ems_gpt_core_temperature_source_history SET evidence='forbidden'",
                        "DELETE FROM ems_gpt_core_temperature_source_history",
                        "INSERT INTO ems_gpt_core_temperature_source_history SELECT * FROM ems_gpt_core_temperature_source_history"):
                with self.assertRaises(self.pymysql.MySQLError):
                    with s.connection() as conn,conn.cursor() as c:c.execute(sql)
        finally:
            # DBA cleanup only in isolated disposable CI database.
            with self.admin.cursor() as c:
                c.execute("DELETE FROM ems_gpt_core_temperature_source_history WHERE room_entity_id=%s",(room,))
                c.execute("DELETE FROM ems_gpt_core_temperature_15 WHERE entity_id IN (%s,%s)",(old,new))
                for table in ("ems_gpt_hp_history_15","ems_gpt_hp_history_15_recovery"):
                    c.execute("DELETE FROM "+table+" WHERE slot_start_utc=%s",(start,))

    def test_z_shared_core_temperature_late_arrival_and_read_only_grant(self):
        from ems_gpt_hp.learning_data import decode_snapshot, hour_at
        from ems_gpt_hp.shared_temperature import CHANNELS, SOURCE
        from test_learning_app import MAPPING, states
        from datetime import timezone
        with self.admin.cursor() as c:
            c.execute("SELECT MAX(slot_start_utc) FROM ems_gpt_hp_slot_15")
            latest=c.fetchone()[0]
        start=hour_at(latest.replace(tzinfo=timezone.utc))+timedelta(hours=1) if latest is not None else START
        s=Store(self.store.config,MAPPING["room"],start,MAPPING["outdoor"])
        for i in range(15):
            at=start+timedelta(minutes=i)
            s.add_sample(decode_snapshot(states(at),MAPPING,at,skip=CHANNELS))
        end=start+timedelta(minutes=15)
        self.assertTrue(s.materialize(end,TZ)["caught_up"])
        before=s.quarters(end,1)[-1]
        self.assertIsNone(before["room"])
        self.assertAlmostEqual(before["co_electric_kwh"],.3)
        published=end+timedelta(minutes=20)
        with self.admin.cursor() as c:
            for k,v in [("room",22.),("outdoor",-2.)]:
                c.execute("INSERT INTO ems_gpt_core_temperature_15 VALUES (%s,%s,%s,%s,%s)",
                          (MAPPING[k],start.replace(tzinfo=None),v,SOURCE,published.replace(tzinfo=None)))
        s.materialize(published,TZ)
        row=next(r for r in s.quarters(published,1) if r["slot_start_utc"].replace(tzinfo=timezone.utc)==start)
        self.assertEqual(row["room"],22);self.assertEqual(row["outdoor"],-2)
        self.assertAlmostEqual(row["co_electric_kwh"],.3)
        self.assertEqual(s.shared_recovery_counts(published),{"room":1,"outdoor":1})
        with s.connection() as conn,conn.cursor() as c:
            c.execute("SELECT room,outdoor FROM ems_gpt_hp_slot_15 WHERE slot_start_utc=%s",(start.replace(tzinfo=None),))
            self.assertEqual(c.fetchone(),{"room":22.,"outdoor":-2.})
            with self.assertRaises(self.pymysql.err.OperationalError):
                c.execute("UPDATE ems_gpt_core_temperature_15 SET temperature_c=0")

    def test_zz_execution_forecast_selects_strictly_prior_archived_batch(self):
        from datetime import timezone
        from ems_gpt_hp.learning_data import aware
        start=START.replace(minute=0,second=0,microsecond=0)+timedelta(days=100)
        q=timedelta(minutes=15)
        def record(origin,estimate,null_at=None):
            steps=[dict(start_utc=origin+i*q,candidate_kwh=None if origin+i*q==null_at else estimate,
                        core_proxy_kwh=0.1,persistence_24h_mean_kwh=0.2) for i in range(192)]
            return self.store.record_forecast(dict(status="RESEARCH_PARTIAL",training_examples=100,steps=steps),origin)
        record(start-2*q,1.0)
        record(start-q,2.0,null_at=start)
        record(start,3.0)
        result={aware(r["slot_start_utc"]):r["candidate_kwh"]
                for r in self.store.execution_forecast_slots(start,start+timedelta(hours=168))}
        self.assertIn(start,result)
        self.assertIsNone(result[start])  # chosen prior batch has a gap; do not backfill older 1.0
        self.assertEqual(result[start+q],3.0)
        self.assertEqual(len(result),192)


    def test_z_fast_quarter_recovery_keeps_raw_minute_gap(self):
        from ems_gpt_hp.recorder_recovery import recover_rows
        from test_history_seed import fixture
        from test_learning_app import START
        # The isolated CI database only. Use a distinct period after all
        # existing fixtures; do not materialize unrelated historical windows.
        t=START+timedelta(days=80);q=timedelta(minutes=15);h=4*q
        for i,row in enumerate(minutes(start=t,n=60)):
            if i!=14:self.store.add_sample(row)
        before=self.store.continuity(t+h+timedelta(minutes=1))
        self.assertEqual(before["missing_minutes"],1)
        self.assertIn(t,self.store.recovery_quarter_targets(t,t+q))
        data,ev=fixture(3);data["hour"]={}
        offset=int((t-START).total_seconds()*1000)
        for obj in data["five"].values():
            for row in obj["rows"]:row[0]+=offset;row[1]+=offset
        for seq in ev.values():
            for row in seq:row[0]+=offset
        rows,hours=recover_rows(data,ev,t,{"quarters":{t},"hour":False},
                                t+q+timedelta(minutes=5),quarter_only=True)
        self.assertEqual(self.store.insert_recovered_history(rows,hours),{"quarters":1,"hours":0})
        self.assertEqual(self.store.insert_recovered_history(rows,hours),{"quarters":0,"hours":0})
        self.assertEqual(self.store.recovery_quarter_targets(t,t+q),set())
        after=self.store.continuity(t+h+timedelta(minutes=1))
        self.assertEqual(before,after)
        coverage=self.store.gap_coverage(after,t+h+timedelta(minutes=5),t+h)
        self.assertEqual(coverage["status"],"COVERED")
        self.assertEqual(coverage["recovered"],1)
        self.assertEqual(coverage["missing"],0)
        for sql in ("UPDATE ems_gpt_hp_history_15_recovery SET electric=0",
                    "DELETE FROM ems_gpt_hp_history_15_recovery"):
            with self.assertRaises(self.pymysql.MySQLError):
                with self.store.connection() as conn,conn.cursor() as cur:cur.execute(sql)

