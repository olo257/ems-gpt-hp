"""Synthetic archives only: verify analytics without changing Core/HP writes."""
from contextlib import contextmanager
import copy
from datetime import datetime, timedelta, timezone
import threading
import unittest
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from ems_gpt_hp.core_settlement import Missing, canonical, digest, reconcile
from ems_gpt_hp.core_settlement_analysis import (
    EXPECTED, PAGE, Q, WINDOW, SettlementAnalysisStore, SettlementAnalysisWorker,
    read_metric, summarize_window, end_at, window_grid,
)
from ems_gpt_hp.learning_app import Status
from test_core_settlement import fixture

ZONE=ZoneInfo("Europe/Warsaw")
START=datetime(2026,1,1,0,0,tzinfo=timezone.utc)
END=START+WINDOW

def evidence():
    h,s,p,t=fixture()
    for m in s:
        m.update(hp_heat_consumption_w=200,hp_cool_consumption_w=100,dhw_power_w=300)
    return reconcile(h,s,p,t)

def archived(e,stamp=START):
    e=copy.deepcopy(e)
    e["slot_start_utc"]=stamp.isoformat()
    e["slot_id"]=stamp.strftime("%Y%m%dT%H%MZ")
    return dict(slot_start_utc=stamp.replace(tzinfo=None),slot_id=e["slot_id"],
                plan_run_id=e["plan_run_id"],ppd_run_id=e["ppd_run_id"],attempt_id=e["attempt_id"],
                evidence_json=canonical(e),evidence_sha256=digest(e))

def rows_in_window(e,n):
    return [read_metric(archived(e,START+i*Q)) for i in range(n)]

class FakeCursor:
    def __init__(self, data, headers):
        self.data=data
        self.headers=headers
        self.calls=[]
        self.page=[]
    def execute(self, query, params=()):
        self.calls.append((query,params))
        if query.startswith("SELECT DISTINCT"):
            start,end=params
            self.page=[{"slot_start_utc":s} for s in self.headers if start<=s<end]
        elif query.startswith("SELECT"):
            _,start,end,after,limit=params
            self.page=[r for r in self.data if start<=r["slot_start_utc"]<end and
                       r["slot_start_utc"]>after][:limit]
    def fetchall(self):return self.page
    def __enter__(self):return self
    def __exit__(self,*args):pass

class FakeStore(SettlementAnalysisStore):
    def __init__(self,data,headers=()):
        self.cursor=FakeCursor(data,headers)
        self.connections=0
    @contextmanager
    def connection(self):
        self.connections+=1
        yield Mock(cursor=lambda:self.cursor)

class AnalysisTests(unittest.TestCase):
    def test_conditioning_excludes_dhw(self):
        r=read_metric(archived(evidence()))
        self.assertAlmostEqual(r["conditioning_actual_kwh"],.075)
        self.assertAlmostEqual(r["dhw_actual_kwh"],.075)
        e=evidence()
        self.assertAlmostEqual(e["actual"]["hp_electric_kwh"],.15)
        self.assertEqual(r["conditioning_forecast_kwh"],e["plan"]["hp_forecast_kwh"])

    def test_signed_import_export_decomposition_negative_prices(self):
        e=evidence()
        # Synthetic archived evidence with the same signed prices in every minute.
        buy,sell=-.25,-.08
        e.update(buy_pln_kwh=buy,sell_pln_kwh=sell)
        for m in e["minute_samples"]:m.update(rce_buy_pln_kwh=buy,rce_sell_pln_kwh=sell)
        for k in ("actual","plan"):
            d=e[k];d["net_pln"]=d["import_kwh"]*buy-d["export_kwh"]*sell
        e["net_delta_pln"]=e["actual"]["net_pln"]-e["plan"]["net_pln"]
        r=read_metric(archived(e))
        self.assertAlmostEqual(r["net_delta_pln"],e["net_delta_pln"])
        self.assertAlmostEqual(r["import_delta_pln"],(e["actual"]["import_kwh"]-e["plan"]["import_kwh"])*buy)
        self.assertAlmostEqual(r["export_effect_pln"],-(e["actual"]["export_kwh"]-e["plan"]["export_kwh"])*sell)

    def test_partial_and_empty_never_impute_cost_or_wape(self):
        e=evidence();report=summarize_window(rows_in_window(e,2),START,END,ZONE)
        self.assertEqual(report["accepted_slots"],2)
        self.assertEqual(report["missing_slots"],EXPECTED-2)
        self.assertFalse(report["complete_window"])
        self.assertAlmostEqual(report["observed_net_pln"],2*e["actual"]["net_pln"])
        self.assertEqual(report["conditioning_error"]["paired_slots"],2)
        self.assertEqual(sum(d["expected_slots"] for d in report["days"]),EXPECTED)
        self.assertEqual(sum(d["accepted_slots"] for d in report["days"]),2)
        empty=summarize_window([],START,END,ZONE)
        self.assertNotIn("observed_net_pln",empty)
        self.assertNotIn("conditioning_error",empty)
        self.assertNotIn("net_delta_pln",empty["groups"]["auto_origin_only"])
        self.assertTrue(all("net_delta_pln" not in d for d in empty["days"]))

    def test_real_zero_conditioning_is_valid_but_wape_undefined(self):
        e=evidence()
        for m in e["minute_samples"]:m.update(hp_heat_consumption_w=0,hp_cool_consumption_w=0)
        e["actual"]["hp_electric_kwh"]=.075
        r=read_metric(archived(e))
        result=summarize_window([r],START,END,ZONE)
        self.assertEqual(result["conditioning_actual_kwh"],0)
        self.assertEqual(result["conditioning_error"]["paired_slots"],1)
        self.assertIsNone(result["conditioning_error"]["wape_pct"])

    def test_manual_origin_not_equivalent_to_changed_decision(self):
        e=evidence()
        automatic=read_metric(archived(e))
        e["ppd"]["PV_EV"]["origin"]="MANUAL_BLOCK"
        unchanged=read_metric(archived(e,START+Q))
        e["ppd"]["PV_EV"]["planned"]="ON"
        changed=read_metric(archived(e,START+2*Q))
        report=summarize_window([automatic,unchanged,changed],START,END,ZONE)
        self.assertEqual(report["groups"]["auto_origin_only"]["accepted_slots"],1)
        self.assertEqual(report["groups"]["any_manual_origin"]["accepted_slots"],2)
        self.assertEqual(report["manual_slots"],2)
        self.assertEqual(report["changed_effective_slots"],1)
        self.assertEqual(report["ppd_processes"]["PV_EV"]["manual_observations"],2)
        self.assertEqual(report["ppd_processes"]["PV_EV"]["effective_changes"],1)

    def test_hash_identity_contract_and_supposed_valid_hash_not_enough(self):
        e=evidence();r=archived(e);r["evidence_sha256"]="0"*64
        with self.assertRaisesRegex(Missing,"ARCHIVE_INTEGRITY"):read_metric(r)
        r=archived(e);r["plan_run_id"]="different"
        with self.assertRaisesRegex(Missing,"ARCHIVE_IDENTITY"):read_metric(r)
        e["actual"]["hp_electric_kwh"]+=1
        with self.assertRaisesRegex(Missing,"ARCHIVE_ENERGY"):read_metric(archived(e))
        e=evidence();e["actual"]["net_pln"]+=1
        with self.assertRaisesRegex(Missing,"ARCHIVE_MONEY"):read_metric(archived(e))
        e=evidence();e["actual"]["import_kwh"]+=1
        with self.assertRaisesRegex(Missing,"ARCHIVE_ENERGY"):read_metric(archived(e))
        e=evidence();e["minute_samples"][3]["rce_sell_pln_kwh"]+=1
        with self.assertRaisesRegex(Missing,"ARCHIVE_PRICE"):read_metric(archived(e))

    def test_reject_duplicate_missing_minute_and_nan(self):
        e=evidence();e["minute_samples"][1]["second_in_slot"]=e["minute_samples"][0]["second_in_slot"]
        with self.assertRaisesRegex(Missing,"ARCHIVE_EVIDENCE"):read_metric(archived(e))
        e=evidence();r=read_metric(archived(e))
        with self.assertRaisesRegex(Missing,"INVALID_ANALYSIS_COVERAGE"):
            summarize_window([r,r],START,END,ZONE)
        with self.assertRaisesRegex(Missing,"INVALID_ANALYSIS_COVERAGE"):
            summarize_window([read_metric(archived(e,END))],START,END,ZONE)
        r=archived(e);r["evidence_json"]='{"a":NaN}'
        with self.assertRaises(ValueError):read_metric(r)

    def test_dst_expected_local_day_denominators(self):
        for start,target,expected in ((datetime(2026,3,27,tzinfo=timezone.utc),"2026-03-29",92),
                                      (datetime(2026,10,23,tzinfo=timezone.utc),"2026-10-25",100)):
            report=summarize_window([],start,start+WINDOW,ZONE)
            day=next(d for d in report["days"] if d["local_day"]==target)
            self.assertEqual(day["expected_slots"],expected)
            self.assertEqual(day["full_local_day_slots"],expected)
            self.assertFalse(day["partial_local_day"])
            self.assertEqual(sum(d["expected_slots"] for d in report["days"]),EXPECTED)

    def test_full_snapshot_bounded_pages_and_read_only(self):
        e=evidence();data=[archived(e,s) for s in window_grid(START,END)]
        store=FakeStore(data)
        report=store.read_window(START,END,ZONE,threading.Event())
        self.assertEqual(store.connections,1)
        self.assertEqual(report["accepted_slots"],EXPECTED)
        self.assertTrue(report["complete_window"])
        self.assertEqual(report["conditioning_error"]["paired_slots"],EXPECTED)
        self.assertAlmostEqual(report["net_delta_pln"],EXPECTED*(e["actual"]["net_pln"]-e["plan"]["net_pln"]))
        self.assertEqual(len(store.cursor.calls),1+EXPECTED//PAGE+1)
        self.assertTrue(all(q.startswith("SELECT") and args[-1]==PAGE for q,args in store.cursor.calls[1:]))
        self.assertIn("REPEATABLE READ",store.cursor.calls[0][0])
        self.assertLess(report["evidence_bytes"],16*1024*1024)

    def test_budget_and_integrity_failure_no_partial_result(self):
        e=evidence();bad=archived(e,START+Q);bad["evidence_sha256"]="0"*64
        store=FakeStore([archived(e),bad])
        with self.assertRaisesRegex(Missing,"ARCHIVE_INTEGRITY"):
            store.read_window(START,END,ZONE,threading.Event())
        store=FakeStore([]);clock=iter([0.,13.])
        with self.assertRaisesRegex(Missing,"ANALYSIS_BUDGET"):
            store.read_window(START,END,ZONE,threading.Event(),monotonic=lambda:next(clock))
        self.assertEqual(len(store.cursor.calls),1)

    def test_collector_coverage_uses_the_same_archive_snapshot_as_costs(self):
        stamps=[START+i*Q for i in range(3)]
        headers=[stamp.replace(tzinfo=None) for stamp in stamps]
        store=FakeStore([archived(evidence(),stamps[0])],headers)
        # A previous collector attempt rejected the now-archived quarter.
        rejections={stamps[0]:("MINUTE_COVERAGE",14),stamps[1]:("FORECAST_CHANGED","forecast_load_kwh")}
        report=store.read_window(START,END,ZONE,threading.Event(),rejections=rejections)
        coverage=report["collector_coverage"]
        self.assertEqual(coverage["archived_slots"],report["accepted_slots"])
        self.assertEqual(coverage["rejection_reasons"],{"FORECAST_CHANGED":1})
        self.assertEqual(coverage["pending_slots"],1)
        self.assertEqual(sum(d["archived_slots"] for d in report["collector_coverage_days"]),report["accepted_slots"])
        self.assertEqual(store.connections,1)
        self.assertEqual(sum(q.startswith("SELECT DISTINCT") for q,_ in store.cursor.calls),1)

    def test_worker_disabled_does_not_read_and_timing(self):
        store=Mock();s=Status();stop=threading.Event()
        SettlementAnalysisWorker(False,store,s,stop,ZONE,settlement_snapshot=lambda:None,clock=lambda:END).tick()
        self.assertFalse(store.mock_calls)
        self.assertEqual(s.get()["core_settlement_analysis"]["state"],"DISABLED")
        at=[END];snapshot=[None]
        worker=SettlementAnalysisWorker(True,store,s,stop,ZONE,
            settlement_snapshot=lambda:snapshot[0],clock=lambda:at[0])
        worker.tick();worker.tick()
        store.read_window.assert_not_called()
        end=end_at(at[0])
        snapshot[0]=(end-WINDOW,end,at[0],{})
        store.read_window.return_value=summarize_window([],end-WINDOW,end,ZONE)
        worker.tick()
        at[0]+=timedelta(minutes=6)
        worker.tick()  # The quarter rolled over, but the collector has not finished it.
        self.assertEqual(store.read_window.call_count,1)
        end=end_at(at[0])
        snapshot[0]=(end-WINDOW,end,at[0],{})
        store.read_window.return_value=summarize_window([],end-WINDOW,end,ZONE)
        worker.tick();worker.tick()
        self.assertEqual(store.read_window.call_count,2)
        self.assertEqual(tuple(store.read_window.call_args.args[:2]),(end-WINDOW,end))
        self.assertEqual(s.get()["core_settlement_analysis"]["window_end_utc"],end)
        self.assertEqual(s.get()["core_settlement_analysis"]["state"],"NO_DATA")
        self.assertFalse(s.get()["core_settlement_analysis"]["actuation"])

    def test_worker_failure_isolated_and_stale_report(self):
        store=Mock();s=Status();s.update(core_settlement={"state":"SCANNING"})
        at=[END];end=end_at(END)
        store.read_window.return_value=summarize_window([],end-WINDOW,end,ZONE)
        def collector_snapshot():
            end=end_at(at[0])
            return end-WINDOW,end,at[0],{}
        worker=SettlementAnalysisWorker(True,store,s,threading.Event(),ZONE,
            settlement_snapshot=collector_snapshot,clock=lambda:at[0])
        worker.tick()
        stale=s.view(END+timedelta(minutes=31))["core_settlement_analysis"]
        self.assertEqual(stale["state"],"STALE")
        self.assertNotIn("accepted_slots",stale)
        at[0]+=timedelta(minutes=15)
        store.read_window.side_effect=Missing("ARCHIVE_INTEGRITY")
        worker.tick()
        self.assertEqual(s.get()["core_settlement_analysis"]["state"],"UNAVAILABLE")
        self.assertEqual(s.get()["core_settlement"]["state"],"SCANNING")
        self.assertNotIn("accepted_slots",s.get()["core_settlement_analysis"])

if __name__=="__main__":unittest.main()
