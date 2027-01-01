"""Synthetic Core 0.41.8 oracles; never uses household data."""
import copy
from datetime import timedelta
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch

from ems_gpt_hp.core_economic_replay import (
    Reference, ReplayUnavailable, replay_trace, EconomicReplayWorker, COST_TOL,
)
from ems_gpt_hp.core_publication_evidence import optimizer_digest
from ems_gpt_hp.core_published_rows import FIELDS, row_digest
from ems_gpt_hp.learning_app import Status
from test_core_publication_evidence import linked_fixture
from test_core_replay_archive import ATTEMPT, RUN, START, raw

ORACLES=json.loads((Path(__file__).parent/"fixtures/core_economic_replay_v1.json").read_text())


def payload(case=ORACLES[0]):
    p=linked_fixture()
    p["runtime_provenance"]["app_version"]="0.41.8"
    e=p["stages"][2]
    e["optimizer_inputs"]=copy.deepcopy(case["inputs"])
    e["optimizer_result"]=copy.deepcopy(case["result"])
    p["stages"][0]["rows"]=copy.deepcopy(e["optimizer_inputs"]["rows"])
    p["stages"][1]["rows"]=copy.deepcopy(e["optimizer_inputs"]["rows"])
    bind(p)
    return p


def bind(p):
    e=p["stages"][2]
    p["publication_evidence"]["optimizer_sha256"]=optimizer_digest(e)
    rows=[dict(slot_start_utc=r["slot_start_utc"],**{k:round(f[name],precision)
           for k,(name,precision) in FIELDS.items()})
          for r,f in zip(e["optimizer_inputs"]["rows"],e["optimizer_result"]["flows"])]
    m=dict(contract="PUBLISHED_FLOW_ROWS_V1",status="AVAILABLE",run_id=RUN,
           optimizer_sha256=p["publication_evidence"]["optimizer_sha256"],rows=rows)
    m["rows_sha256"]=row_digest(m)
    p["published_flow_rows"]=m


class ReplayTests(unittest.TestCase):
    def test_six_frozen_production_solver_oracles(self):
        for case in ORACLES:
            with self.subTest(case=case["name"]):
                report=replay_trace(raw(payload(case)),ATTEMPT,RUN)
                self.assertEqual(report["state"],"OBJECTIVE_MATCH",report)
                self.assertLessEqual(abs(report["gap_equal_soc_pln"]),COST_TOL)
                self.assertLessEqual(abs(report["gap_policy_pln"]),COST_TOL)
                self.assertAlmostEqual(report["archived_objective_pln"],case["result"]["objective_pln"],places=5)
                for key in ("archived_breakdown","reference_equal_soc_breakdown","reference_breakdown"):
                    d=report[key]
                    self.assertAlmostEqual(d["market_net_pln"]+d["degradation_pln"]+d["margin_penalty_pln"],
                        report["archived_objective_pln"],places=5)
                self.assertFalse(report["actuation"])
                self.assertEqual(report["settlement"],"NOT_VALIDATED")
    def test_core_04119_real_solver_frozen_oracles(self):
        suite=json.loads((Path(__file__).parent/"fixtures/core_economic_replay_04119.json").read_text())
        self.assertEqual(suite["core_version"],"0.41.19")
        self.assertGreaterEqual(len(suite["cases"]),12)
        for case in suite["cases"]:
            for version in ("0.41.19","0.41.20"):
                with self.subTest(case=case["name"],version=version):
                    p=payload(case);p["runtime_provenance"]["app_version"]=version
                    report=replay_trace(raw(p),ATTEMPT,RUN)
                    self.assertEqual(report["state"],"OBJECTIVE_MATCH",report)
                    self.assertLessEqual(abs(report["gap_equal_soc_pln"]),COST_TOL)
                    self.assertLessEqual(abs(report["gap_policy_pln"]),COST_TOL)
        p=payload();p["runtime_provenance"]["app_version"]="0.41.21"
        self.assertEqual(replay_trace(raw(p),ATTEMPT,RUN)["reason"],"UNSUPPORTED_RUNTIME")

    def test_legacy_and_unverified_publication(self):
        p=payload();p["runtime_provenance"]["app_version"]="0.41.7"
        self.assertEqual(replay_trace(raw(p),ATTEMPT,RUN)["reason"],"UNSUPPORTED_RUNTIME")
        p=payload();p["published_flow_rows"]["rows"][0]["planned_buy_kwh"]+=1
        self.assertEqual(replay_trace(raw(p),ATTEMPT,RUN)["reason"],"UNVERIFIED_PUBLICATION")
    def test_unsupported_parameters_fail_closed(self):
        for key in ("grid_charge_caps","allow_buy_target_shortfall","economic_target_selection"):
            p=payload();del p["stages"][2]["optimizer_inputs"][key];bind(p)
            self.assertEqual(replay_trace(raw(p),ATTEMPT,RUN)["reason"],"UNSUPPORTED_PARAMETER_SET")
        p=payload();p["stages"][2]["optimizer_inputs"]["new_policy"]=True;bind(p)
        self.assertEqual(replay_trace(raw(p),ATTEMPT,RUN)["reason"],"UNSUPPORTED_PARAMETER_SET")
    def test_invalid_selected_cost(self):
        p=payload();p["stages"][2]["optimizer_result"]["objective_pln"]+=1;bind(p)
        self.assertEqual(replay_trace(raw(p),ATTEMPT,RUN)["reason"],"SELECTED_AUDIT_FAILED")
    def test_clock_budget(self):
        self.assertEqual(replay_trace(raw(payload()),ATTEMPT,RUN,deadline=0,clock=lambda:1)["reason"],"TIME_BUDGET")
    def test_required_contract_and_live_feed(self):
        p=copy.deepcopy(ORACLES[0]["inputs"]);flows=ORACLES[0]["result"]["flows"]
        p["grid_charge_caps"]=[15]*8
        with self.assertRaisesRegex(ReplayUnavailable,"ARCHIVED_TRANSITION_REJECTED"):
            Reference(p).solve(flows)
    def test_unknown_reference_does_not_infer_savings(self):
        r=replay_trace(raw(payload()),ATTEMPT,RUN,deadline=0,clock=lambda:1)
        self.assertNotIn("gap_equal_soc_pln",r)
    def test_worker_reads_once_per_archive_without_write(self):
        p=payload()
        store=Mock(spec=["audit_latest","read_verified"])
        store.audit_latest.return_value=((START,ATTEMPT),ATTEMPT,RUN)
        store.read_verified.return_value=raw(p)
        status=Status();stop=threading.Event()
        current=[START]
        worker=EconomicReplayWorker(True,store,status,stop,clock=lambda:current[0])
        worker.tick()
        self.assertEqual(status.get()["core_economic_replay"]["state"],"OBJECTIVE_MATCH")
        current[0]+=timedelta(seconds=61)
        worker.tick()
        self.assertEqual(store.read_verified.call_count,1)
        stop.set()
        current[0]+=timedelta(seconds=61)
        worker.tick()
        self.assertEqual(store.audit_latest.call_count,2)
    def test_disabled_does_not_read_sql(self):
        store=Mock();status=Status()
        worker=EconomicReplayWorker(False,store,status,threading.Event(),clock=lambda:START)
        worker.tick()
        self.assertEqual(store.mock_calls,[])
        self.assertEqual(status.get()["core_economic_replay"]["state"],"DISABLED")

