"""Synthetic fixture, no real site data."""
import copy
from datetime import datetime,timedelta,timezone
import threading
import unittest
from zoneinfo import ZoneInfo
from unittest.mock import Mock
from ems_gpt_hp.core_settlement import (
    Q, PAGE, FULL_RECHECK, RETRY_SAME_EVIDENCE, PROCESSES, Missing, reconcile, verified_trace, summarize,
    SettlementWorker, digest, classify_coverage, classify_daily_coverage)
from ems_gpt_hp.learning_app import Status
from test_core_economic_replay import payload
from test_core_replay_archive import ATTEMPT,RUN,raw

PPD_ID="36db2a2b-ec5a-45ba-a3cb-1c4cb297c83e"

def fixture(case=None, index=0):
    p=payload() if case is None else payload(case)
    n=len(p["stages"][2]["optimizer_inputs"]["rows"])
    p["result"]["rows"]=n
    p["publication_evidence"].update(expected_slots=n,published_slots=n)
    p["stages"][-1]["rows"]=n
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

def recorder_row(h,i,mode="discharge_positive",battery=120):
    from ems_gpt_hp.core_settlement import RECORDER_SOURCE,canonical
    minute=h["slot_start_utc"]+timedelta(minutes=i)
    aware=minute.replace(tzinfo=timezone.utc)
    vals=dict(soc=50,pv=300,load=450,grid=-600,battery_direct=battery,
              hp_heat_consumption=200,dhw_power=0,hp_cool_consumption=0)
    e=dict(source=RECORDER_SOURCE,estimate=True,observation_utc=(aware+timedelta(seconds=3)).isoformat(),
           channels={k:dict(value=v,state_at_utc=aware.isoformat()) for k,v in vals.items()})
    if mode is not None:e["battery_power_mode"]=mode
    return dict(minute_start_utc=minute,recovered_at_utc=minute+timedelta(hours=1),
                source=RECORDER_SOURCE,evidence_json=canonical(e))


class RecoveredEconomicTests(unittest.TestCase):
    def test_partial_complete_missing_and_archive(self):
        from ems_gpt_hp.core_settlement_analysis import read_metric
        from test_core_settlement_analysis import archived
        h,s,p,t=fixture()
        start=h["slot_start_utc"].replace(tzinfo=timezone.utc)
        live=reconcile(h,s,p,t)
        self.assertNotIn("quality",live)
        partial=copy.deepcopy(s);partial[-1]["grid_power_w"]=None
        for originals in (partial,s[:-1]):
            e=reconcile(h,originals,p,t,recorder=[recorder_row(h,14),recorder_row(h,13)])
            self.assertEqual((e["quality"],e["live_minutes"],e["recovered_minutes"]),("RECOVERED",14,1))
            self.assertAlmostEqual(e["actual"]["net_pln"],live["actual"]["net_pln"])
            self.assertAlmostEqual(e["actual"]["battery_discharge_kwh"],.002)
            self.assertEqual(read_metric(archived(e,start))["recovered_minutes"],1)
            summary=summarize([e],start,start+Q)
            self.assertEqual((summary["live_slots"],summary["recovered_slots"],summary["recovered_minutes"]),(0,1,1))
            self.assertFalse(e["eligible_for_live_settlement"])
        self.assertIsNotNone(e["recorder_provenance"]["14"]["evidence"])
        self.assertEqual(reconcile(h,s,p,t,recorder=[recorder_row(h,14)]),live)

    def test_reject_duplicate_missing_bad_tariff_future_unknown(self):
        import json
        h,s,p,t=fixture()
        row=recorder_row(h,14)
        for samples,rec,reason in (
            (s[:-2], [row], "MINUTE_COVERAGE"),
            (s[:-2]+[s[0]], [row], "DUPLICATE_MINUTE"),
            (s[:-1], [row,row], "RECORDER_IDENTITY"),
            (s[:-1], [dict(row,source="LIVE")], "RECORDER_IDENTITY"),
            (s[:-1], [recorder_row(h,14,mode=None)], "RECORDER_BATTERY_MODE")):
            with self.subTest(reason=reason), self.assertRaisesRegex(Missing,reason):
                reconcile(h,samples,p,t,recorder=rec)
        bad=copy.deepcopy(s);bad[-1]["grid_power_w"]=None;bad[-1]["rce_sell_pln_kwh"]+=1
        with self.assertRaisesRegex(Missing,"SAMPLED_PRICE_CHANGED"):reconcile(h,bad,p,t,recorder=[row])
        e=json.loads(row["evidence_json"]);e["channels"]["grid"]["state_at_utc"]=(h["slot_start_utc"].replace(tzinfo=timezone.utc)+Q).isoformat()
        with self.assertRaisesRegex(Missing,"RECORDER_TIME"):
            reconcile(h,s[:-1],p,t,recorder=[dict(row,evidence_json=json.dumps(e))])
        recovered=reconcile(h,s[:-1],p,t,recorder=[recorder_row(h,14,mode=None)],legacy_battery_mode="charge_positive")
        self.assertEqual(recovered["recorder_provenance"]["14"]["battery_mode_basis"],"LEGACY_CONFIG")
        self.assertAlmostEqual(recovered["actual"]["battery_charge_kwh"],.002)

    def test_worker_archives_recovered_without_modifying_input(self):
        h,s,p,t=fixture();s[-1]["grid_power_w"]=None
        store=Mock();store.candidates.return_value=[h];store.trace_for.return_value=t
        store.read_slot.return_value=(s,p);store.read_recorder_slot.return_value=[recorder_row(h,14)]
        store.summary.return_value={};store.coverage_stamps.return_value=(set(),set())
        SettlementWorker(True,store,Status(),threading.Event()).tick()
        self.assertEqual(store.archive.call_args.args[0]["quality"],"RECOVERED")
        self.assertIsNone(s[-1]["grid_power_w"])


class RecoveryQueueTests(unittest.TestCase):
    def setup_queue(self):
        h,s,p,trace=fixture();stamp=h["slot_start_utc"].replace(tzinfo=timezone.utc)
        at=[stamp+timedelta(hours=2)];status=Status();st=Mock()
        st.candidates.return_value=[];st.summary.return_value={};st.coverage_stamps.return_value=({stamp},set())
        st.trace_for.return_value=trace;st.read_slot.return_value=(s[:-1],p)
        st.read_recorder_slot.return_value=[recorder_row(h,14)]
        st.recovery_index.return_value={stamp:(1,stamp+timedelta(hours=1))}
        st.headers_for.return_value=[h]
        w=SettlementWorker(True,st,status,threading.Event(),clock=lambda:at[0])
        w.cursor=stamp-Q  # chronological scan already passed the missing quarter
        w.reason_slots[stamp]=("MINUTE_COVERAGE","14")
        return h,s,p,trace,stamp,at,status,st,w

    def expose_candidates(self, store, headers):
        def candidates(start, end, after, *, exclude=()):
            return [header for stamp, header in sorted(headers.items(), reverse=True)
                    if start <= stamp < min(end, after) and stamp not in exclude][:PAGE]
        store.candidates.side_effect=candidates

    def test_priority_and_restart_from_durable_recorder_without_cursor(self):
        h,s,p,t,stamp,at,status,st,w=self.setup_queue()
        w.tick()
        self.assertEqual(st.archive.call_args.args[0]["quality"],"RECOVERED")
        self.assertEqual(status.get()["core_settlement"]["recovery_queue"]["attempted_slots"],1)
        self.assertIsNone(w.cursor)
        w2=SettlementWorker(True,st,Status(),threading.Event(),clock=lambda:at[0])
        st.archive.reset_mock();w2.tick();st.archive.assert_called_once()

    def test_same_evidence_cooldown_new_recorder_bypasses(self):
        h,s,p,t,stamp,at,status,st,w=self.setup_queue()
        st.read_slot.return_value=(s[:-2],p);w.tick();st.archive.assert_not_called()
        self.assertEqual(w.reason_slots[stamp][0],"MINUTE_COVERAGE")
        st.headers_for.reset_mock();at[0]+=timedelta(minutes=1);w.tick();st.headers_for.assert_not_called()
        st.recovery_index.return_value={stamp:(2,at[0])}
        st.read_recorder_slot.return_value=[recorder_row(h,13),recorder_row(h,14)]
        at[0]+=timedelta(minutes=1);w.tick();st.archive.assert_called_once()
        self.assertEqual(st.archive.call_args.args[0]["recovered_minutes"],2)

    def test_same_evidence_cooldown_applies_to_recent_and_backfill(self):
        for path in ("recent", "candidates"):
            with self.subTest(path=path):
                h,s,p,_,stamp,at,_,st,w=self.setup_queue()
                self.expose_candidates(st,{stamp:h})
                st.headers_for.return_value=[]
                st.read_slot.return_value=(s[:-2],p)
                existing=recorder_row(h,14)
                if path=="recent":
                    at[0]=stamp+timedelta(minutes=20)
                    existing["recovered_at_utc"]=(at[0]-timedelta(minutes=1)).replace(tzinfo=None)
                st.read_recorder_slot.return_value=[existing]
                st.recovery_index.return_value={stamp:(1,existing["recovered_at_utc"].replace(tzinfo=timezone.utc))}
                cursor=stamp if path=="recent" else stamp+Q

                w.cursor=cursor
                w.tick()
                st.read_slot.assert_called_once_with(h)
                st.read_recorder_slot.assert_called_once_with(h)
                st.archive.assert_not_called()  # 14/15 complete

                at[0]+=timedelta(minutes=1)
                w.cursor=cursor
                w.tick()
                st.trace_for.assert_called_once()
                st.read_slot.assert_called_once_with(h)
                st.read_recorder_slot.assert_called_once_with(h)

                new=recorder_row(h,13)
                new["recovered_at_utc"]=at[0].replace(tzinfo=None)
                st.recovery_index.return_value={stamp:(2,at[0])}
                st.read_recorder_slot.return_value=[new,existing]
                at[0]+=timedelta(minutes=1)
                w.cursor=cursor
                w.tick()
                st.archive.assert_called_once()
                self.assertEqual(st.archive.call_args.args[0]["recovered_minutes"],2)

    def test_same_evidence_retries_at_fifteen_minutes(self):
        h,s,p,_,stamp,at,_,st,w=self.setup_queue()
        self.expose_candidates(st,{stamp:h})
        st.read_slot.return_value=(s[:-2],p)
        w.tick()
        at[0]+=RETRY_SAME_EVIDENCE-timedelta(minutes=1)
        w.cursor=stamp+Q
        w.tick()
        st.read_slot.assert_called_once_with(h)

        at[0]+=timedelta(minutes=1)
        w.cursor=stamp+Q
        w.tick()
        self.assertEqual(st.read_slot.call_count,2)
        st.archive.assert_not_called()

    def test_six_hour_review_can_visit_a_cooling_slot(self):
        h,s,p,_,stamp,at,_,st,w=self.setup_queue()
        self.expose_candidates(st,{stamp:h})
        signature=st.recovery_index.return_value
        st.recovery_index.return_value={}
        st.read_slot.return_value=(s[:-2],p)
        at[0]-=FULL_RECHECK-timedelta(minutes=1)
        w.tick()
        st.read_slot.assert_not_called()
        at[0]+=FULL_RECHECK-timedelta(minutes=1)
        st.recovery_index.return_value=signature
        w.tick()
        st.read_slot.assert_called_once_with(h)

        at[0]+=timedelta(minutes=1)
        w.tick()
        self.assertEqual(st.read_slot.call_count,2)
        self.assertEqual(w.cursor,stamp)
        st.archive.assert_not_called()

    def test_exclusion_before_pagination_leaves_room_for_older_slots(self):
        h,s,p,_,stamp,at,_,st,w=self.setup_queue()
        newer={stamp+i*Q:dict(h,slot_start_utc=(stamp+i*Q).replace(tzinfo=None))
               for i in range(1,PAGE+1)}
        self.expose_candidates(st,{stamp:h,**newer})
        signature=(1,at[0]-timedelta(minutes=1))
        st.recovery_index.return_value=dict.fromkeys(newer,signature)
        w.recovery_seen=dict.fromkeys(newer,(signature,at[0]-timedelta(minutes=1)))
        w.cursor=stamp+(PAGE+1)*Q

        w.tick()
        st.read_slot.assert_called_once_with(h)
        self.assertEqual(w.cursor,stamp)

    def test_permanent_not_priority_and_forecast_audit_retains_gate(self):
        h,s,p,t,stamp,at,status,st,w=self.setup_queue()
        w.reason_slots[stamp]=("FORECAST_CHANGED",("forecast_load_kwh",))
        h["forecast_load_kwh"]+=.1
        w.tick();st.archive.assert_not_called()
        report=status.get()["core_settlement"]
        self.assertEqual(report["coverage_168h"]["permanent_rejected_slots"],1)
        self.assertEqual(report["coverage_168h"]["temporary_rejected_slots"],0)
        self.assertEqual(report["forecast_audit"]["checked_slots"],1)
        self.assertAlmostEqual(report["forecast_audit"]["max_abs_delta_kwh"]["forecast_load_kwh"],.1)
        st.headers_for.reset_mock();at[0]+=timedelta(minutes=1);w.tick();st.headers_for.assert_not_called()
        self.assertIn(stamp,st.candidates.call_args_list[-2].kwargs["exclude"])

    def test_optional_index_failure_no_live_block(self):
        h,s,p,t,stamp,at,status,st,w=self.setup_queue()
        self.expose_candidates(st,{stamp:h})
        st.read_slot.return_value=(s[:-2],p)
        w.tick()
        st.archive.assert_not_called()

        st.recovery_index.side_effect=RuntimeError("optional index down")
        st.read_slot.return_value=(s,p)
        at[0]+=timedelta(minutes=1)
        w.tick();st.archive.assert_called_once()
        self.assertEqual(status.get()["core_settlement"]["recovery_queue"]["state"],"UNAVAILABLE")
        self.assertNotIn("quality",st.archive.call_args.args[0])

    def test_recovered_cost_and_latency_only_from_recovered_minutes(self):
        from ems_gpt_hp.core_settlement import recovered_economics
        from test_core_settlement_analysis import archived
        from ems_gpt_hp.core_settlement_analysis import read_metric
        h,s,p,t=fixture();stamp=h["slot_start_utc"].replace(tzinfo=timezone.utc)
        row=recorder_row(h,14);e=reconcile(h,s[:-1],p,t,recorder=[row])
        at=row["recovered_at_utc"]+timedelta(seconds=30)
        r=recovered_economics(e,at)
        self.assertAlmostEqual(r["recovered_export_kwh"],.01)
        self.assertAlmostEqual(r["recovered_net_pln"],-.01*e["sell_pln_kwh"])
        self.assertEqual(r["recovered_latency_seconds"],30)
        a=archived(e,stamp);a["archived_at_utc"]=at
        self.assertEqual(read_metric(a)["recovered_latency_seconds"],30)
        summary=summarize([e],stamp,stamp+Q,archived_times=[at])
        self.assertAlmostEqual(summary["recovered_net_pln"],r["recovered_net_pln"])
        self.assertEqual(summary["recovered_latency_max_seconds"],30)


class SettlementTests(unittest.TestCase):
    def test_partial_original_minute_still_rejected(self):
        h,s,ppd,trace=fixture()
        s[-1]["grid_power_w"]=None
        with self.assertRaisesRegex(Missing,"MISSING_NUMERIC"):
            reconcile(h,s,ppd,trace)


    def test_settlement_minimum_core_version_and_strict_stable_format(self):
        for version in ("0.41.8","0.41.9","0.41.10","0.41.11","0.41.12","0.41.13","0.41.14","0.41.15","0.41.16","0.41.17","0.41.99","0.42.0","1.0.0"):
            p=payload()
            p["runtime_provenance"]["app_version"]=version
            self.assertEqual(verified_trace(raw(p),ATTEMPT,RUN)["core_version"],version)
        for version in ("0.41.7","0.40.999","0.9.999","0.41.17-dev","0.41.017","0.41","0.41.17.1","garbage"):
            with self.subTest(version=version):
                p=payload()
                p["runtime_provenance"]["app_version"]=version
                with self.assertRaisesRegex(Missing,"UNSUPPORTED_CORE"):
                    verified_trace(raw(p),ATTEMPT,RUN)

    def test_future_version_never_bypasses_schema_link_or_flow_validation(self):
        from ems_gpt_hp.core_settlement_analysis import read_metric
        from test_core_settlement_analysis import archived
        from test_core_economic_replay import bind, replay_trace
        p=payload();p["runtime_provenance"]["app_version"]="1.0.0"
        h,s,ppd,_=fixture()
        e=reconcile(h,s,ppd,verified_trace(raw(p),ATTEMPT,RUN))
        self.assertEqual(read_metric(archived(e))["core_version"],"1.0.0")
        e["core_version"]="0.41.7"
        with self.assertRaisesRegex(Missing,"ARCHIVE_INTEGRITY"):
            read_metric(archived(e))
        self.assertEqual(replay_trace(raw(p),ATTEMPT,RUN)["reason"],"UNSUPPORTED_RUNTIME")
        bad=copy.deepcopy(p);bad["schema_version"]=2
        with self.assertRaisesRegex(Missing,"INCOMPLETE_TRACE"):
            verified_trace(raw(bad),ATTEMPT,RUN)
        bad=copy.deepcopy(p);bad["publication_evidence"]["optimizer_sha256"]="0"*64
        with self.assertRaisesRegex(Missing,"UNVERIFIED_PUBLICATION"):
            verified_trace(raw(bad),ATTEMPT,RUN)
        bad=copy.deepcopy(p);bad["stages"][2]["optimizer_result"]["objective_pln"]+=100;bind(bad)
        with self.assertRaisesRegex(Missing,"UNVERIFIED_FLOW"):
            verified_trace(raw(bad),ATTEMPT,RUN)

    def test_new_versions_keep_full_settlement_validation(self):
        from ems_gpt_hp.core_settlement_analysis import read_metric
        from test_core_settlement_analysis import archived
        for version in ("0.41.13","0.41.14","0.41.15","0.41.16","0.41.17","0.41.99","0.42.0","1.0.0"):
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

    def test_core_04117_daily_recovery_wire_contract(self):
        import json
        from pathlib import Path
        from ems_gpt_hp.core_settlement_analysis import read_metric
        from test_core_settlement_analysis import archived
        case=json.loads((Path(__file__).parent/"fixtures/core_04117_daily_recovery.json").read_text())
        body=payload(case)
        body["runtime_provenance"]["app_version"]="0.41.17"
        n=len(case["inputs"]["rows"])
        body["result"].update(rows=n,validation_reason="DAILY_CLOSE_SOC_SHORTFALL")
        body["publication_evidence"].update(expected_slots=n,published_slots=n)
        body["stages"][-1]["rows"]=n
        body["stages"].append(dict(sequence=6,stage="DAILY_CLOSE_SOC_SHORTFALL",status="WARNING",reports=case["shortfalls"]))
        trace=verified_trace(raw(body),ATTEMPT,RUN)
        self.assertEqual(len(trace["slots"]),n)
        self.assertAlmostEqual(case["shortfalls"][0]["planned_soc_pct"],38.2)
        self.assertEqual(case["inputs"]["required_soc_pcts"][-1],40.)
        # Construct SQL-like closure evidence from the very same selected flow.
        for i in range(n):
            h,s,p,_=fixture(case,index=i)
            h["plan_validation_reason"]="DAILY_CLOSE_SOC_SHORTFALL"
            e=reconcile(h,s,p,trace)
            self.assertEqual(read_metric(archived(e))["core_version"],"0.41.17")
            self.assertFalse(e["actuation"])
            with self.assertRaisesRegex(Missing,"MINUTE_COVERAGE"):
                reconcile(h,s[:-1],p,trace)
            h["plan_validation_status"]="REJECTED"
            with self.assertRaisesRegex(Missing,"PLAN_NOT_FINAL"):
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
                          c:("UNSUPPORTED_CORE","0.41.7"),d:("MINUTE_COVERAGE","13")}
                totals=classify_coverage(start,end,headers,{a},rejected)
                days=classify_daily_coverage(start,end,headers,{a},rejected,zone)
                self.assertEqual(len(days),1)
                self.assertEqual(days[0]["local_day"],day)
                self.assertEqual(days[0]["expected_slots"],n)
                self.assertEqual(days[0]["forecast_changed_fields"],{"load":1,"hp":1})
                self.assertEqual(days[0]["unsupported_core_versions"],{"0.41.7":1})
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
        st.read_slot.return_value=(s[:-1],p);st.read_recorder_slot.return_value=[];st.summary.return_value={}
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

