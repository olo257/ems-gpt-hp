"""Synthetic fixture, no real site data."""
import copy
from datetime import datetime,timedelta,timezone
import threading
import unittest
from zoneinfo import ZoneInfo
from unittest.mock import Mock
from ems_gpt_hp.core_settlement import (
    Q, PROCESSES, Missing, reconcile, verified_trace, summarize, SettlementWorker, digest, classify_coverage, classify_daily_coverage)
from ems_gpt_hp.learning_app import Status
from test_core_economic_replay import payload
from test_core_replay_archive import ATTEMPT,RUN,raw

PPD_ID="36db2a2b-ec5a-45ba-a3cb-1c4cb297c83e"

def fixture(case=None, index=0):
    p=payload() if case is None else payload(case)
    trace=verified_trace(raw(p),ATTEMPT,RUN)
    start=list(trace["slots"])[index]
    r,f,m=trace["slots"][start]
    local=start.replace(tzinfo=None)+timedelta(hours=1)
    end=local+Q
    slot_id=start.strftime("%Y%m%dT%H%MZ")
    h=dict(slot_start_utc=start.replace(tzinfo=None),slot_id=slot_id,slot_start_local=local,slot_end=end,
        actual_recorded_at=end+timedelta(seconds=30),plan_run_id=RUN,plan_stage="PUBLISHED",
        plan_validation_status="ACCEPTED",plan_published_at=local-timedelta(minutes=2),
        ppd_locked_at=local-timedelta(minutes=1),price_source="PSE_API",
        price_buy_pln_kwh=r["price_buy_pln_kwh"],price_sell_pln_kwh=r["price_sell_pln_kwh"],
        planned_pv_export_kwh=f["pv_export_kwh"],planned_pv_curtail_kwh=f["pv_curtail_kwh"],
        planned_pv_to_cwu_kwh=0.,planned_pv_to_ev_kwh=0.,
        **{k:v for k,v in m.items() if k!="slot_start_utc"},
        **{k:r[k] for k in ("forecast_pv_total_kwh","forecast_load_kwh","forecast_heat_pump_load_kwh")})
    samples=[dict(slot_id=slot_id,slot_start_utc=h["slot_start_utc"],captured_at=local+timedelta(minutes=i,seconds=12),
        grid_power_w=600 if i<10 else -600,pv_power_w=300,load_power_w=450,
        battery_charge_power_w=0,battery_discharge_power_w=0,soc_pct=50,
        hp_heat_consumption_w=200,dhw_power_w=0,hp_cool_consumption_w=0,
        rce_buy_pln_kwh=h["price_buy_pln_kwh"],rce_sell_pln_kwh=h["price_sell_pln_kwh"]) for i in range(15)]
    processes=[dict(slot_id=slot_id,slot_start_utc=h["slot_start_utc"],process_name=x,plan_run_id=RUN,
        ppd_run_id=PPD_ID,eligible=0,published_at=h["ppd_locked_at"],valid_until=end+timedelta(minutes=1),
        module_status="COMPLETED",module_plan_run_id=RUN,module_completed_at=local-timedelta(seconds=30),
        planned_state="OFF",effective_state="OFF",observed_state="IDLE_OR_DISCONNECTED",
        observed_energy_kwh=0,control_origin="AUTO",recorded_at=h["actual_recorded_at"]) for x in sorted(PROCESSES)]
    return h,samples,processes,trace

class SettlementTests(unittest.TestCase):
    def test_settlement_explicit_core_version_compatibility(self):
        for version in ("0.41.8","0.41.9","0.41.10","0.41.11","0.41.12","0.41.13","0.41.14","0.41.15","0.41.16"):
            p=payload()
            p["runtime_provenance"]["app_version"]=version
            self.assertEqual(verified_trace(raw(p),ATTEMPT,RUN)["core_version"],version)
        p=payload()
        p["runtime_provenance"]["app_version"]="0.41.99"
        with self.assertRaisesRegex(Missing,"UNSUPPORTED_CORE"):
            verified_trace(raw(p),ATTEMPT,RUN)

    def test_new_versions_keep_full_settlement_validation(self):
        from ems_gpt_hp.core_settlement_analysis import read_metric
        from test_core_settlement_analysis import archived
        for version in ("0.41.13","0.41.14","0.41.15","0.41.16"):
            with self.subTest(version=version):
                h,s,p,_=fixture()
                body=payload();body["runtime_provenance"]["app_version"]=version
                trace=verified_trace(raw(body),ATTEMPT,RUN)
                e=reconcile(h,s,p,trace)
                self.assertEqual(e["core_version"],version)
                self.assertEqual(read_metric(archived(e))["core_version"],version)
                self.assertFalse(e["actuation"])
                with self.assertRaisesRegex(Missing,"MINUTE_COVERAGE"):
                    reconcile(h,s[:-1],p,trace)
                h["forecast_heat_pump_load_kwh"]+=.01
                with self.assertRaisesRegex(Missing,"FORECAST_CHANGED"):
                    reconcile(h,s,p,trace)

    def test_diagnostics_record_all_forecast_fields_and_minute_count(self):
        h,s,p,t=fixture()
        h["forecast_heat_pump_load_kwh"]+=.01
        h["forecast_load_kwh"]+=.02
        with self.assertRaisesRegex(Missing,"FORECAST_CHANGED") as error:
            reconcile(h,s,p,t)
        self.assertEqual(error.exception.detail,("forecast_load_kwh","forecast_heat_pump_load_kwh"))
        h,s,p,t=fixture()
        for samples,detail in ((s[:-2],"13"),(s+[s[-1]],"16+")):
            with self.assertRaisesRegex(Missing,"MINUTE_COVERAGE") as error:
                reconcile(h,samples,p,t)
            self.assertEqual(error.exception.detail,detail)

    def test_daily_diagnostics_same_grid_and_dst(self):
        zone=ZoneInfo("Europe/Warsaw")
        for start,day,n in ((datetime(2026,3,28,23,tzinfo=timezone.utc),"2026-03-29",92),
                            (datetime(2026,10,24,22,tzinfo=timezone.utc),"2026-10-25",100)):
            with self.subTest(day=day):
                end=start+n*Q
                a,b,c,d,e=[start+i*Q for i in range(5)]
                headers={a,b,c,d,e}
                rejected={a:("OLD",None),b:("FORECAST_CHANGED",("load","hp")),
                          c:("UNSUPPORTED_CORE","0.41.99"),d:("MINUTE_COVERAGE","13")}
                totals=classify_coverage(start,end,headers,{a},rejected)
                days=classify_daily_coverage(start,end,headers,{a},rejected,zone)
                self.assertEqual(len(days),1)
                self.assertEqual(days[0]["local_day"],day)
                self.assertEqual(days[0]["expected_slots"],n)
                self.assertEqual(days[0]["forecast_changed_fields"],{"load":1,"hp":1})
                self.assertEqual(days[0]["unsupported_core_versions"],{"0.41.99":1})
                self.assertEqual(days[0]["minute_sample_counts"],{"13":1})
                for k,v in totals.items():self.assertEqual(days[0][k],v)
                self.assertEqual(sum(days[0][k] for k in ("archived_slots","source_header_missing_slots","pending_slots","rejected_slots")),n)

    def test_retry_recovery_after_missing_trace_is_available(self):
        h,s,p,t=fixture();stamp=h["slot_start_utc"].replace(tzinfo=timezone.utc)
        now=[stamp+2*Q];st=Mock();status=Status()
        st.candidates.return_value=[h]
        st.trace_for.side_effect=[Missing("TRACE_NOT_UNIQUE_OR_PENDING"),t]
        st.read_slot.return_value=(s,p);st.summary.return_value={}
        st.coverage_stamps.return_value=({stamp},set())
        w=SettlementWorker(True,st,status,threading.Event(),clock=lambda:now[0])
        w.tick()
        st.archive.assert_not_called()
        self.assertEqual(status.get()["core_settlement"]["coverage_168h"]["rejected_slots"],1)
        now[0]+=timedelta(minutes=1)
        st.coverage_stamps.return_value=({stamp},{stamp})
        w.tick()
        st.archive.assert_called_once()
        self.assertEqual(status.get()["core_settlement"]["coverage_168h"]["archived_slots"],1)
        self.assertEqual(status.get()["core_settlement"]["coverage_168h"]["rejected_slots"],0)

    def test_sign_separated_and_signed_tariff(self):
        h,s,p,t=fixture()
        e=reconcile(h,s,p,t)
        self.assertAlmostEqual(e["actual"]["import_kwh"],.1)
        self.assertAlmostEqual(e["actual"]["export_kwh"],.05)
        self.assertAlmostEqual(e["actual"]["net_pln"],.1*h["price_buy_pln_kwh"]-.05*h["price_sell_pln_kwh"])
        self.assertAlmostEqual(e["actual"]["hp_electric_kwh"],.05)
        self.assertEqual(e["savings"],"NOT_VALIDATED")
        self.assertEqual(e["invoice"],"NOT_VALIDATED")
        self.assertFalse(e["actuation"])
        self.assertEqual(digest(e),digest(copy.deepcopy(e)))

    def test_zero_is_valid_but_missing_is_not(self):
        h,s,p,t=fixture()
        for r in s:r["grid_power_w"]=0
        self.assertEqual(reconcile(h,s,p,t)["actual"]["import_kwh"],0)
        s[2]["grid_power_w"]=None
        with self.assertRaisesRegex(Missing,"MISSING_NUMERIC"):reconcile(h,s,p,t)

    def test_partial_or_duplicate_minute(self):
        h,s,p,t=fixture()
        with self.assertRaisesRegex(Missing,"MINUTE_COVERAGE"):reconcile(h,s[:-1],p,t)
        s[-1]["captured_at"]=s[-2]["captured_at"]+timedelta(seconds=1)
        with self.assertRaisesRegex(Missing,"DUPLICATE_MINUTE"):reconcile(h,s,p,t)

    def test_replan_while_running(self):
        h,s,p,t=fixture();h["ppd_locked_at"]=h["slot_start_local"]+timedelta(seconds=1)
        with self.assertRaisesRegex(Missing,"MID_SLOT_PLAN_OR_PPD"):reconcile(h,s,p,t)

    def test_changed_tariff_or_forecast_or_flow(self):
        h,s,p,t=fixture();s[0]["rce_sell_pln_kwh"]+=1
        with self.assertRaisesRegex(Missing,"SAMPLED_PRICE_CHANGED"):reconcile(h,s,p,t)
        h,s,p,t=fixture();h["forecast_load_kwh"]+=.1
        with self.assertRaisesRegex(Missing,"FORECAST_CHANGED"):reconcile(h,s,p,t)
        h,s,p,t=fixture();h["planned_buy_kwh"]+=.01
        with self.assertRaisesRegex(Missing,"COMMITTED_FLOW_CHANGED"):reconcile(h,s,p,t)

    def test_ppd_invalid_or_late(self):
        h,s,p,t=fixture()
        with self.assertRaisesRegex(Missing,"PPD_MISSING_OR_DUPLICATE"):reconcile(h,s,p[:-1],t)
        p[-1]["ppd_run_id"]=RUN
        with self.assertRaisesRegex(Missing,"PPD_RUN_MISMATCH"):reconcile(h,s,p,t)
        h,s,p,t=fixture();p[0]["module_completed_at"]=h["slot_start_local"]+timedelta(seconds=2)
        with self.assertRaisesRegex(Missing,"MID_SLOT_PLAN_OR_PPD"):reconcile(h,s,p,t)

    def test_override_and_unknown_observation(self):
        h,s,p,t=fixture();p[0].update(control_origin="MANUAL_FORCE_ON",effective_state="ON",
                                      observed_state=None,observed_energy_kwh=None)
        e=reconcile(h,s,p,t);start=datetime.fromisoformat(e["slot_start_utc"])
        z=summarize([e],start,start+2*Q)
        self.assertEqual(z["override_observations"],1)
        self.assertEqual(z["unknown_observations"],1)
        self.assertEqual(z["missing_slots"],1)
        self.assertFalse(z["complete_window"])
        self.assertNotIn("first_soc_pct",z)
        self.assertNotIn("observed_net_pln",summarize([],start,start+Q))

    def test_ppd_flex_conservation(self):
        h,s,p,t=fixture();h["planned_pv_to_cwu_kwh"]+=1
        with self.assertRaisesRegex(Missing,"PPD_PV_BALANCE_MISMATCH"):reconcile(h,s,p,t)

    def test_legacy_or_forged_trace(self):
        p=payload();p["published_flow_rows"]["rows"][0]["planned_buy_kwh"]+=1
        with self.assertRaisesRegex(Missing,"UNVERIFIED_PUBLICATION"):verified_trace(raw(p),ATTEMPT,RUN)

    def test_worker_no_db_when_disabled(self):
        st=Mock();status=Status();stop=threading.Event()
        SettlementWorker(False,st,status,stop).tick()
        self.assertEqual(st.mock_calls,[])
        self.assertEqual(status.get()["core_settlement"]["state"],"DISABLED")

    def test_worker_missing_no_archive_and_retry(self):
        h,s,p,t=fixture();st=Mock();status=Status();stop=threading.Event()
        st.candidates.return_value=[h];st.trace_for.return_value=t
        st.read_slot.return_value=(s[:-1],p);st.summary.return_value={}
        st.coverage_stamps.return_value=(set(),set())
        worker=SettlementWorker(True,st,status,stop)
        worker.tick()
        st.archive.assert_not_called()
        self.assertEqual(status.get()["core_settlement"]["reasons"],{"MINUTE_COVERAGE":1})

    def test_coverage_partitions_whole_grid_and_excludes_stale_rejections(self):
        start=datetime(2026,12,23,tzinfo=timezone.utc)
        end=start+timedelta(days=7)
        a,b,c,d=[start+i*Q for i in range(4)]
        v=classify_coverage(start,end,{a,b,c},{a,d},
                           {a:("OLD",None),b:("MINUTE_COVERAGE",None),d:("OLD",None)})
        self.assertEqual((v["archived_slots"],v["source_header_missing_slots"],v["pending_slots"],v["rejected_slots"]),(2,668,1,1))
        self.assertEqual(v["rejection_reasons"],{"MINUTE_COVERAGE":1})

    def test_priority_recent_does_not_move_backfill_cursor(self):
        h,s,p,t=fixture(); recent=dict(h,slot_start_utc=h["slot_start_utc"]+Q)
        st=Mock();status=Status();stop=threading.Event()
        st.candidates.side_effect=[[h],[recent]]
        st.trace_for.side_effect=Missing("TRACE_NOT_UNIQUE_OR_PENDING")
        st.summary.return_value={};st.coverage_stamps.return_value=(set(),set())
        worker=SettlementWorker(True,st,status,stop)
        worker.tick()
        self.assertEqual(worker.cursor,h["slot_start_utc"].replace(tzinfo=timezone.utc))
        self.assertEqual(len(worker.reason_slots),2)
        st.archive.assert_not_called()

if __name__=="__main__":unittest.main()

