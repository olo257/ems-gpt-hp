"""Isolated MariaDB CI, synthetic data and separate DB/user, never production."""
import os
from pathlib import Path
import secrets
from datetime import timedelta
import unittest

from ems_gpt_hp.core_settlement import SettlementStore, reconcile, digest
from ems_gpt_hp.core_settlement_analysis import SettlementAnalysisStore, WINDOW
from zoneinfo import ZoneInfo
from threading import Event
from ems_gpt_hp.learning_store import DBConfig
from test_core_settlement import fixture, recorder_row
from test_core_economic_replay import payload
from test_core_replay_archive import ATTEMPT,RUN,raw,row
from ems_gpt_hp.core_replay_archive import ReplayArchive
from ems_gpt_hp.weather_shadow import read_utc

DB="ems_gpt_hp_settlement_ci"
USER="hp_settlement_ci_app"

@unittest.skipUnless(os.environ.get("HP_SQL_INTEGRATION")=="1","isolated MariaDB CI service required")
class SettlementMariaDB(unittest.TestCase):
    def test_views_archive_permissions_and_duplicate_guard(self):
        import pymysql
        root=Path(__file__).resolve().parents[1]/"ems_gpt_hp/sql"
        db=pymysql.connect(host="127.0.0.1",port=3306,user="root",
            password=os.environ["HP_SQL_ROOT_PASSWORD"],autocommit=True)
        self.addCleanup(db.close)
        h,samples,processes,trace=fixture()
        pw=secrets.token_urlsafe(24)
        with db.cursor() as c:
            c.execute("CREATE DATABASE "+DB+" CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
            c.execute("USE "+DB)
            c.execute("""CREATE TABLE ems_gpt_core_slot_calendar (
                slot_id VARCHAR(32) PRIMARY KEY,slot_start_utc DATETIME(6) NOT NULL,
                slot_start_local DATETIME(6) NOT NULL,local_fold INT NOT NULL,
                INDEX ix_local(slot_start_local,local_fold))""")
            c.execute("""CREATE TABLE ems_gpt_slots (
                slot_id VARCHAR(32),slot_start_utc DATETIME(6),slot_start_local DATETIME(6),
                slot_start DATETIME(6) PRIMARY KEY,slot_end DATETIME(6),local_fold INT,
                actual_recorded_at DATETIME(6),plan_run_id VARCHAR(36),plan_stage VARCHAR(24),
                plan_validation_status VARCHAR(24),plan_published_at DATETIME(6),ppd_locked_at DATETIME(6),
                price_source VARCHAR(24),price_buy_pln_kwh DOUBLE,price_sell_pln_kwh DOUBLE,
                soc_start_plan_pct DOUBLE,soc_end_plan_pct DOUBLE,planned_buy_kwh DOUBLE,
                planned_sell_kwh DOUBLE,planned_battery_charge_kwh DOUBLE,planned_battery_discharge_kwh DOUBLE,
                planned_pv_to_bat_kwh DOUBLE,planned_pv_export_kwh DOUBLE,
                planned_pv_to_cwu_kwh DOUBLE,planned_pv_to_ev_kwh DOUBLE,planned_pv_curtail_kwh DOUBLE,
                forecast_pv_total_kwh DOUBLE,forecast_load_kwh DOUBLE,forecast_heat_pump_load_kwh DOUBLE,
                ungranted_sentinel VARCHAR(32))""")
            c.execute("""CREATE TABLE ems_gpt_telemetry_snapshots (
                slot_start DATETIME(6),slot_id VARCHAR(32),slot_start_utc DATETIME(6),captured_at DATETIME(6) PRIMARY KEY,
                grid_power_w DOUBLE,pv_power_w DOUBLE,load_power_w DOUBLE,battery_charge_power_w DOUBLE,
                battery_discharge_power_w DOUBLE,soc_pct DOUBLE,hp_heat_consumption_w DOUBLE,dhw_power_w DOUBLE,
                hp_cool_consumption_w DOUBLE,rce_buy_pln_kwh DOUBLE,rce_sell_pln_kwh DOUBLE,payload_json LONGTEXT)""")
            c.execute("""CREATE TABLE ems_gpt_core_process_decisions (
                slot_start DATETIME(6),slot_id VARCHAR(32),process_name VARCHAR(32),plan_run_id VARCHAR(36),
                ppd_run_id VARCHAR(36),eligible INT,published_at DATETIME(6),valid_until DATETIME(6),
                PRIMARY KEY(slot_start,process_name))""")
            c.execute("""CREATE TABLE ems_gpt_core_module_runs (
                run_id VARCHAR(36) PRIMARY KEY,module_name VARCHAR(32),status VARCHAR(24),
                input_watermark VARCHAR(80),completed_at DATETIME(6))""")
            c.execute("""CREATE TABLE ems_gpt_core_process_execution (
                id BIGINT AUTO_INCREMENT PRIMARY KEY,command_id VARCHAR(36),slot_start DATETIME(6),
                slot_id VARCHAR(32),process_name VARCHAR(32),planned_state VARCHAR(16),effective_state VARCHAR(16),
                observed_state VARCHAR(24),observed_energy_kwh DOUBLE,control_origin VARCHAR(24),recorded_at DATETIME(6))""")
            c.execute("""CREATE TABLE ems_gpt_planner_traces (
                attempt_id VARCHAR(36) PRIMARY KEY,run_id VARCHAR(36),created_at DATETIME(6),
                status VARCHAR(24),trace_json LONGTEXT)""")
            for script in ("core_trace_archive.sql","core_settlement.sql"):
                for statement in (root/script).read_text().split(";"):
                    # SQL comments in files must not contain semicolons.
                    stripped="\n".join(line for line in statement.splitlines() if not line.lstrip().startswith("--")).strip()
                    if stripped:c.execute(stripped)
            c.execute("""CREATE TABLE ems_gpt_core_recorder_minute_shadow (
                minute_start_utc DATETIME(6) PRIMARY KEY,recovered_at_utc DATETIME(6),
                source VARCHAR(48),evidence_json LONGTEXT)""")
            c.execute("CREATE USER %s@'%%' IDENTIFIED BY %s",(USER,pw))
            c.execute(f"GRANT SELECT (minute_start_utc,source,recovered_at_utc,evidence_json) ON {DB}.ems_gpt_core_recorder_minute_shadow TO '{USER}'@'%'")
            for view in ("ems_gpt_hp_settlement_slots_v1","ems_gpt_hp_settlement_samples_v1","ems_gpt_hp_settlement_ppd_v1"):
                c.execute(f"GRANT SELECT ON {DB}.{view} TO '{USER}'@'%'")
            for table in ("ems_gpt_hp_core_trace_archive","ems_gpt_hp_core_settlement_v1"):
                c.execute(f"GRANT SELECT, INSERT ON {DB}.{table} TO '{USER}'@'%'")
            c.execute(f"GRANT SELECT (attempt_id,run_id,created_at,status,trace_json) ON {DB}.ems_gpt_planner_traces TO '{USER}'@'%'")
            def insert(table,d):
                c.execute(f"INSERT INTO {table} ({','.join(d)}) VALUES ({','.join(['%s']*len(d))})",tuple(d.values()))
            insert("ems_gpt_core_slot_calendar",dict(slot_id=h["slot_id"],slot_start_utc=h["slot_start_utc"],
                slot_start_local=h["slot_start_local"],local_fold=0))
            insert("ems_gpt_slots",dict(h,slot_start=h["slot_start_local"],local_fold=0,ungranted_sentinel="private"))
            for r in samples[:-1]:insert("ems_gpt_telemetry_snapshots",dict(r,slot_start=h["slot_start_local"],payload_json="{}"))
            insert("ems_gpt_core_recorder_minute_shadow",recorder_row(h,14))
            first=processes[0]
            insert("ems_gpt_core_module_runs",dict(run_id=first["ppd_run_id"],module_name="ppd",
                status=first["module_status"],input_watermark=RUN,completed_at=first["module_completed_at"]))
            for p in processes:
                insert("ems_gpt_core_process_decisions",dict(slot_start=h["slot_start_local"],
                    **{k:p[k] for k in ("slot_id","process_name","plan_run_id","ppd_run_id","eligible","published_at","valid_until")}))
                insert("ems_gpt_core_process_execution",dict(slot_start=h["slot_start_local"],command_id=None,
                    **{k:p[k] for k in ("slot_id","process_name","planned_state","effective_state","observed_state",
                                      "observed_energy_kwh","control_origin","recorded_at")}))
            source=row(payload());source.pop("payload_bytes")
            insert("ems_gpt_planner_traces",source)
        conf=DBConfig("127.0.0.1",3306,DB,USER,pw)
        start=read_utc(h["slot_start_utc"]);end=start+timedelta(minutes=15)
        self.assertEqual(ReplayArchive(conf).capture(ATTEMPT),"ARCHIVED")
        store=SettlementStore(conf)
        rows=store.candidates(start,end,end)
        self.assertEqual(len(rows),1)
        idx=store.recovery_index(start,end)
        self.assertEqual(idx[start][0],1)
        self.assertEqual(store.headers_for([start]),rows)
        self.assertEqual(store.candidates(start,end,end,exclude=[start]),[])
        measurements,ppd=store.read_slot(rows[0])
        e=reconcile(rows[0],measurements,ppd,store.trace_for(RUN),recorder=store.read_recorder_slot(rows[0]))
        self.assertEqual(e["quality"],"RECOVERED")
        self.assertTrue(store.archive(e,end))
        self.assertFalse(store.archive(e,end))
        self.assertEqual(store.candidates(start,end,end),[])
        self.assertEqual(store.recovery_index(start,end),{})
        self.assertEqual(store.headers_for([start]),[])
        self.assertEqual(store.summary(start,end)["accepted_slots"],1)
        # 0.5.10 reads the existing archive through the same minimally scoped account.
        analysis=SettlementAnalysisStore(conf).read_window(end-WINDOW,end,ZoneInfo("Europe/Warsaw"),Event(),
            rejections={start:("MINUTE_COVERAGE",14)})
        self.assertEqual(analysis["collector_coverage"]["archived_slots"],analysis["accepted_slots"])
        self.assertEqual(analysis["collector_coverage"]["rejected_slots"],0)
        self.assertEqual(analysis["accepted_slots"],1)
        self.assertEqual(analysis["recovered_slots"],1)
        self.assertFalse(analysis["complete_window"])
        self.assertAlmostEqual(analysis["net_delta_pln"],e["net_delta_pln"])
        self.assertAlmostEqual(analysis["conditioning_actual_kwh"],.05)
        self.assertEqual(analysis["ppd_processes"]["PV_EV"]["manual_observations"],0)
        # SQL user cannot read underlying telemetry or private fields, or mutate any evidence.
        for stmt in ("SELECT payload_json FROM ems_gpt_telemetry_snapshots",
                     "SELECT ungranted_sentinel FROM ems_gpt_slots",
                     "SELECT * FROM ems_gpt_core_process_execution",
                     "UPDATE ems_gpt_core_recorder_minute_shadow SET source='LIVE'",
                     "UPDATE ems_gpt_hp_core_settlement_v1 SET evidence_sha256='bad'",
                     "DELETE FROM ems_gpt_hp_core_settlement_v1",
                     "UPDATE ems_gpt_hp_settlement_slots_v1 SET plan_run_id='bad'"):
            with self.assertRaises(pymysql.MySQLError):
                with store.connection() as conn,conn.cursor() as c:c.execute(stmt)
        # Insert a second UTC calendar mapping to the same wall-time. The
        # view must exclude the ambiguous slot, while the archive is untouched.
        with db.cursor() as c:
            c.execute("INSERT INTO ems_gpt_core_slot_calendar VALUES (%s,%s,%s,1)",
                      ("synthetic-fold",h["slot_start_utc"]+timedelta(hours=1),h["slot_start_local"]))
            c.execute("SELECT COUNT(*) FROM ems_gpt_hp_settlement_slots_v1")
            self.assertEqual(c.fetchone()[0],0)
        self.assertEqual(store.summary(start,end)["accepted_slots"],1)
