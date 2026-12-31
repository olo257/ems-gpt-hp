import copy
from datetime import timedelta
import threading
import unittest
from unittest.mock import Mock

from test_core_replay_archive import fixture, raw, ATTEMPT, RUN, START
from ems_gpt_hp.core_trace_audit import audit_trace, AuditWorker
from ems_gpt_hp.learning_app import Status


def audited_fixture():
    p = fixture()
    rows = p["stages"][1]["rows"]
    # Native + HP = 0.4 kWh, PV 0.01; one charging slot,
    # one battery sale, one positive-PV export, rest battery-neutral.
    rows[1].update(sale_window=True, buy_window=False, price_sell_pln_kwh=1.5)
    rows[2].update(forecast_pv_total_kwh=.8, price_sell_pln_kwh=.5)
    p["stages"][0]["rows"][1]["price_sell_pln_kwh"]=1.5
    p["stages"][0]["rows"][2]["price_sell_pln_kwh"]=.5
    entry=p["stages"][2]
    entry["optimizer_inputs"] = dict(rows=copy.deepcopy(rows), initial_soc_pct=47,
        capacity_kwh=15,reserve_pct=15,eta_c=.9,eta_d=.95,degradation=.01,min_margin=.03,
        max_power_kw=5,slot_minutes=15,sale_floor_pct=[15]*8,terminal_soc_pct=40,
        soc_step_pct=.1,max_soc_pct=100,required_soc_pcts=[15]*8,
        battery_sales_enabled=True,allow_terminal_shortfall=False,max_grid_import_kw=12)
    flows=[];soc=47
    for i,r in enumerate(rows):
        pv=r["forecast_pv_total_kwh"];load=.4
        gc=pc=gl=bl=bs=dc=cc=pe=cu=0.
        gl=max(0,load-pv)
        if i==0:
            cc=.45;gc=.5
        elif i==1:
            dc=.6;bl=.39;bs=.18;gl=0
        elif i==2:
            pe=.4
        end=soc+(cc-dc)/15*100
        cost=(gl+gc)*r["price_buy_pln_kwh"]-(pe+bs)*r["price_sell_pln_kwh"]+bl*.01+bs*.04
        flows.append(dict(soc_start_pct=soc,soc_end_pct=end,pv_kwh=pv,load_kwh=load,
            pv_to_bat_kwh=pc,grid_charge_kwh=gc,grid_load_kwh=gl,battery_to_load_kwh=bl,
            battery_sell_kwh=bs,battery_discharge_internal_kwh=dc,battery_charge_internal_kwh=cc,
            pv_export_kwh=pe,pv_curtail_kwh=cu,slot_cost_pln=cost))
        soc=end
    entry["optimizer_result"]=dict(flows=flows,objective_pln=round(sum(f["slot_cost_pln"] for f in flows),6))
    return p


class AuditTests(unittest.TestCase):
    def audit(self,p):return audit_trace(raw(p),ATTEMPT,RUN)
    def test_valid_physics_and_objective(self):
        r=self.audit(audited_fixture())
        self.assertEqual(r,dict(outcome="CHECKS_PASSED",calls={"CHECKS_PASSED":1},reasons={},publication="LEGACY_UNBOUND",runtime="LEGACY_MISSING",flow_rows="LEGACY_MISSING",row_reasons=[]))
    def test_one_decode_per_validation(self):
        from unittest.mock import patch
        from ems_gpt_hp.core_replay_archive import _strict_json
        from ems_gpt_hp.core_settlement import verified_trace
        from ems_gpt_hp.core_economic_replay import replay_trace
        from test_core_economic_replay import payload
        body=raw(payload())
        for module,fn in (("core_trace_audit",lambda:audit_trace(body,ATTEMPT,RUN,include_metadata=True)),
                          ("core_settlement",lambda:verified_trace(body,ATTEMPT,RUN)),
                          ("core_economic_replay",lambda:replay_trace(body,ATTEMPT,RUN))):
            with patch("ems_gpt_hp."+module+"._strict_json",wraps=_strict_json) as decode:
                fn();self.assertEqual(decode.call_count,1,module)

    def test_strings_for_decimal(self):
        p=audited_fixture()
        p["stages"][2]["optimizer_inputs"]["eta_c"]="0.9"
        p["stages"][2]["optimizer_result"]["flows"][0]["grid_load_kwh"]="0.39"
        self.assertEqual(self.audit(p)["outcome"],"CHECKS_PASSED")
    def test_each_violation(self):
        for field,value,code in (
            ("grid_load_kwh",.2,"LOAD_BALANCE"),
            ("pv_export_kwh",.1,"PV_BALANCE"),
            ("battery_charge_internal_kwh",.2,"CHARGE_EFFICIENCY"),
            ("battery_discharge_internal_kwh",.1,"DISCHARGE_EFFICIENCY"),
            ("soc_end_pct",51,"SOC_ENERGY_BALANCE"),
            ("soc_start_pct",48,"SOC_CONTINUITY"),
            ("grid_charge_kwh",4,"GRID_IMPORT_LIMIT"),
            ("slot_cost_pln",100,"SLOT_OBJECTIVE"),
            ("battery_sell_kwh",.1,"SALE_WINDOW_OR_PRICE"),
            ("pv_export_kwh",.1,"PV_EXPORT_NONPOSITIVE")):
            with self.subTest(field=field,value=value):
                p=audited_fixture();p["stages"][2]["optimizer_result"]["flows"][0][field]=value
                r=self.audit(p);self.assertEqual(r["outcome"],"VIOLATION");self.assertIn(code,r["reasons"])
    def test_full_horizon_cost(self):
        p=audited_fixture();p["stages"][2]["optimizer_result"]["objective_pln"]+=.01
        self.assertIn("HORIZON_OBJECTIVE",self.audit(p)["reasons"])
    def test_changed_input(self):
        p=audited_fixture();p["stages"][2]["optimizer_inputs"]["rows"][0]["forecast_heat_pump_load_kwh"]=0
        self.assertIn("CHANGED_ENERGY_INPUT",self.audit(p)["reasons"])
    def test_required_and_terminal(self):
        p=audited_fixture();v=p["stages"][2]["optimizer_inputs"]
        v["required_soc_pcts"]=[90]*8;v["terminal_soc_pct"]=90
        r=self.audit(p);self.assertIn("SOC_REQUIRED",r["reasons"]);self.assertIn("TERMINAL_SOC",r["reasons"])
    def test_low_initial_soc_not_fictitiously_raised(self):
        p=audited_fixture();entry=p["stages"][2];entry["optimizer_inputs"].update(initial_soc_pct=10.05,reserve_pct=15,required_soc_pcts=[10]*8,terminal_soc_pct=15,allow_terminal_shortfall=True)
        for f in entry["optimizer_result"]["flows"]:
            f["soc_start_pct"]-=37;f["soc_end_pct"]-=37
        # A low initial SOC is valid, but this fixture later sells below reserve.
        r=self.audit(p);self.assertNotIn("SOC_CONTINUITY",r["reasons"]);self.assertIn("SALE_FLOOR",r["reasons"])
    def test_missing_is_not_zero(self):
        for v in (None,True,"nan",""):
            p=audited_fixture();p["stages"][2]["optimizer_result"]["flows"][0]["grid_load_kwh"]=v
            self.assertEqual(self.audit(p)["outcome"],"INCOMPLETE_EVIDENCE")
    def test_missing_and_failed_call(self):
        p=audited_fixture();bad=copy.deepcopy(p["stages"][2]);bad["optimizer_result"]=None
        p["stages"].append(bad)
        self.assertEqual(self.audit(p)["outcome"],"INCOMPLETE_EVIDENCE")
        bad["status"]="REJECTED"
        self.assertEqual(self.audit(p)["outcome"],"CHECKS_PASSED")
    def test_not_last_or_cheapest(self):
        p=audited_fixture();bad=copy.deepcopy(p["stages"][2]);bad["optimizer_result"]["objective_pln"]-=1
        p["stages"].insert(2,bad)
        r=self.audit(p);self.assertEqual(r["outcome"],"VIOLATION");self.assertEqual(r["calls"],{"VIOLATION":1,"CHECKS_PASSED":1})
    def test_legacy_fixture_cannot_pass(self):
        self.assertEqual(self.audit(fixture())["outcome"],"INCOMPLETE_EVIDENCE")


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.time=START;self.store=Mock()
        self.status=Status();self.stop=threading.Event()
        self.store.audit_window.return_value=((START,ATTEMPT),2)
        self.store.audit_latest.return_value=None
        self.store.audit_page.side_effect=[[((START,ATTEMPT),ATTEMPT,RUN)],[]]
        self.store.read_verified.return_value=raw(audited_fixture())
        self.worker=AuditWorker(True,self.store,self.status,self.stop,clock=lambda:self.time)
    def get(self):return self.status.get()["core_trace_audit"]
    def test_disabled_no_sql(self):
        w=AuditWorker(False,self.store,self.status,self.stop,clock=lambda:self.time);w.tick()
        self.store.audit_window.assert_not_called();self.assertEqual(self.get()["state"],"DISABLED")
    def test_complete_cycle_and_restart(self):
        self.store.audit_window.return_value=((START,ATTEMPT),1)
        self.worker.tick();s=self.get()
        self.assertEqual(s["state"],"CYCLE_COMPLETE");self.assertEqual(s["checked"],1)
        self.assertEqual(s["full_replay_status"],"NOT_VALIDATED")
        self.worker.tick();self.assertEqual(self.store.read_verified.call_count,1)
    def test_distinct_integrity_vs_incomplete(self):
        self.store.read_verified.return_value=None
        self.worker.tick();self.assertEqual(self.get()["outcomes"],{"INTEGRITY_ERROR":1})
        self.assertEqual(self.get()["state"],"COVERAGE_CHANGED")
    def test_sql_retry_no_leak(self):
        self.store.read_verified.side_effect=RuntimeError("secret")
        self.worker.tick();self.assertEqual(self.get()["state"],"RETRYING")
        self.assertEqual(self.get()["checked"],0);self.assertNotIn("secret",str(self.get()))
    def test_priority_independent_of_completed_cycle(self):
        self.store.audit_latest.return_value=((START.replace(tzinfo=None),ATTEMPT),ATTEMPT,RUN)
        self.store.audit_window.return_value=((START,ATTEMPT),1)
        self.worker.tick()
        self.assertEqual(self.get()["state"],"CYCLE_COMPLETE")
        self.assertEqual(self.get()["latest"]["state"],"CHECKED")
        self.assertEqual(self.get()["checked"],1)
        self.time+=timedelta(seconds=60);self.worker.tick()
        self.assertEqual(self.store.read_verified.call_count,2) # cached priority and one historical read
        self.store.audit_latest.return_value=((START.replace(tzinfo=None)+timedelta(seconds=1),RUN),ATTEMPT,RUN)
        self.time+=timedelta(seconds=60);self.worker.tick()
        self.assertEqual(self.store.read_verified.call_count,3)
        self.assertEqual(self.get()["checked"],1)
    def test_priority_failure_does_not_destroy_cycle(self):
        self.store.audit_latest.side_effect=RuntimeError("secret")
        self.worker.tick()
        self.assertEqual(self.get()["latest"]["state"],"RETRYING")
        self.assertEqual(self.get()["checked"],1)
        self.assertNotIn("secret",str(self.get()))
    def test_actual_keyset_two_pages(self):
        self.store.audit_page.side_effect=[[((START,ATTEMPT),ATTEMPT,RUN),((START,RUN),ATTEMPT,RUN)],[]]
        self.worker.tick();self.assertEqual(self.get()["checked"],2);self.assertEqual(self.get()["state"],"SCANNING")
        self.time+=timedelta(seconds=60);self.worker.tick()
        self.assertEqual(self.get()["state"],"CYCLE_COMPLETE")
        self.assertEqual(self.store.audit_page.call_args.args[1],(START,RUN))

