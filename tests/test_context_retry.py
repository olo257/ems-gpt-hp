"""Regression: one missing recent pair may block A/B, not other work."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock,patch
from ems_gpt_hp.learning_app import ResearchWorker,Status
from ems_gpt_hp.forecast_checkpoint import ForecastCheckpoint
from ems_gpt_hp.forecast_inputs import A_MODEL_KIND,context_gaps,inputs,quality
from test_forecast_inputs import seed,SLOT
from test_recovery_forecast import ORIGIN,options

class RetryContext(unittest.TestCase):
    def setUp(self):
        self.origin=ORIGIN
        self.at=ORIGIN+timedelta(minutes=3)
        self.store=Mock()
        self.status=Status()
        self.status.update(database="CONNECTED",finalized_minute_utc=self.at.isoformat())
        self.store.materialize.return_value={"caught_up":True}
        self.store.latest_run.return_value={"finished_at_utc":ORIGIN,"status":"RESEARCH_COMPLETE"}
        self.store.latest_forecast_batch.return_value={"forecast_id":"old","issued_at_utc":ORIGIN-SLOT,
            "model_kind":A_MODEL_KIND,"status":"INSUFFICIENT_VALID_HISTORY"}
        self.store.seed_counts.return_value={}
        self.rows=[seed(ORIGIN-i*SLOT) for i in range(96,0,-1)]
        self.worker=ResearchWorker(options(),self.store,self.status,threading.Event(),clock=lambda:self.at)
        self.worker.seed_learning_checked=True
        self.worker.seed_forecast_checked=True

    def test_one_missing_quarter_then_recovery_issues_at_new_origin(self):
        self.store.forecast_quarters.return_value=self.rows[1:]
        report={"status":"RESEARCH_COMPLETE","steps":[],"input_quality":{"a":{"context_paired_slots":96}}}
        with patch("ems_gpt_hp.learning_app.evaluate_quarterly",return_value=report) as evaluate:
            self.worker.tick()
            evaluate.assert_not_called()
            self.store.forecast_quarters.assert_called_once_with(ORIGIN,1)
            retry=self.status.get()["forecast_context_retry"]
            self.assertEqual(retry["paired_slots"],95)
            self.assertEqual(retry["gaps"][0]["slot_start_utc"],(ORIGIN-96*SLOT).isoformat())
            self.at+=timedelta(minutes=1)
            self.store.forecast_quarters.return_value=self.rows
            self.worker.tick()
            self.store.record_forecast.assert_called_once_with(report,ORIGIN)
            evaluate.assert_called_once()
            self.assertEqual(self.status.get()["forecast_context_retry"]["trigger"],"CONTEXT_READY")
        self.assertEqual(self.store.latest_forecast_batch.return_value["forecast_id"],"old")

    def test_complete_batch_does_not_probe(self):
        self.store.latest_forecast_batch.return_value["status"]="RESEARCH_COMPLETE"
        self.worker.tick()
        self.store.forecast_quarters.assert_not_called()

    def test_other_rejection_with_complete_context_does_not_probe(self):
        self.worker.context_blocked=False
        self.worker.tick()
        self.store.forecast_quarters.assert_not_called()

    def test_same_origin_never_reissues_on_context_retry(self):
        self.store.latest_forecast_batch.return_value["issued_at_utc"]=ORIGIN
        self.worker.tick()
        self.store.forecast_quarters.assert_not_called()

    def test_b_requires_actual_causal_availability(self):
        b=self.store.latest_forecast_batch.return_value
        b["status"]="RESEARCH_COMPLETE"
        state={"model_shadow":{"latest":{"forecast_id":"old","reason":"MISSING_CAUSAL_24H_CONTEXT"}}}
        rows=list(self.rows)
        rows[-1]=seed(ORIGIN-SLOT,imported_at_utc=self.at+timedelta(minutes=1))
        self.store.forecast_quarters.return_value=rows
        self.assertFalse(self.worker.context_retry_due(b,ORIGIN,self.at,state))
        self.assertEqual(self.status.get()["forecast_context_retry"]["gaps"][0]["reasons"],["NOT_AVAILABLE_AT_DECISION"])
        self.assertTrue(self.worker.context_retry_due(b,ORIGIN,self.at+timedelta(minutes=2),state))

    def test_probe_throttled_and_diagnostics_distinguish_channels(self):
        rows=list(self.rows)
        rows[-1]=seed(ORIGIN-SLOT,electric=None,outdoor=None)
        self.store.forecast_quarters.return_value=rows
        batch=self.store.latest_forecast_batch.return_value
        self.assertFalse(self.worker.context_retry_due(batch,ORIGIN,self.at,{}))
        self.assertFalse(self.worker.context_retry_due(batch,ORIGIN,self.at,{}))
        self.store.forecast_quarters.assert_called_once()
        gaps=context_gaps(inputs(rows,ORIGIN),ORIGIN)
        self.assertEqual(gaps[0]["reasons"],["CO_MISSING","OUTDOOR_MISSING_OR_INVALID"])

    def test_quality_keeps_measured_zero_and_reports_causal_gap(self):
        rows=list(self.rows)
        rows[-1]=seed(ORIGIN-SLOT,electric=0,imported_at_utc=self.at+timedelta(minutes=2))
        q=quality(inputs(rows,ORIGIN),ORIGIN,self.at)
        self.assertEqual(q["a"]["context_gaps"],[])
        self.assertEqual(q["b"]["context_gaps"][0]["reasons"],["NOT_AVAILABLE_AT_DECISION"])
        self.assertEqual(q["zero_co_slots"],1)

class ThermalDiagnostic(unittest.TestCase):
    def test_out_of_bounds_fit_is_reoptimized_with_distance(self):
        import numpy as np
        from ems_gpt_hp.thermal_calibration import _fit
        x=np.random.default_rng(42).normal(size=(80,5))
        y=x@np.array([-.02,.001,.1,.2,.1])
        reasons={};details={}
        fit=_fit(list(zip(x,y)),.5,reasons,details)
        self.assertIsNotNone(fit)
        self.assertAlmostEqual(fit[1]["loss_kw_k"],.005)
        self.assertEqual(details["fit_method"],"PHYSICAL_CONSTRAINED_LS")
        self.assertEqual(details["rank"],5)
        v=details["bound_violations"]["loss_kw_k"]
        self.assertAlmostEqual(v["distance_outside"],.205)
        self.assertNotIn("parameters",details)

class SharedContextGate(unittest.TestCase):
    """Core publishes asynchronously; A must not archive an incomplete origin."""
    def setUp(self):
        RetryContext.setUp(self)
        from dataclasses import replace
        self.worker.options=replace(self.worker.options,shared_temperature_from=ORIGIN-timedelta(days=2))
        self.store.shared_recovery_counts.return_value={"room":0,"outdoor":0}
        self.store.latest_forecast_batch.return_value.update(
            status="RESEARCH_COMPLETE",issued_at_utc=ORIGIN-timedelta(hours=6))
        self.report={"status":"RESEARCH_COMPLETE","steps":[],
                     "input_quality":{"a":{"context_paired_slots":96}}}

    def test_scheduled_waits_for_canonical_temperature_and_commit_margin(self):
        with patch("ems_gpt_hp.learning_app.evaluate_quarterly",return_value=self.report) as evaluate:
            self.store.forecast_quarters.return_value=self.rows[:-1]+[seed(ORIGIN-SLOT,outdoor=None)]
            self.worker.tick()
            self.assertEqual(self.status.get()["research"],"WAITING_SHARED_CONTEXT")
            self.assertEqual(self.status.get()["forecast"],"RESEARCH_COMPLETE")
            self.assertEqual(self.status.get()["forecast_context_retry"]["gaps"][0]["reasons"],
                             ["OUTDOOR_MISSING_OR_INVALID"])
            self.store.record_forecast.assert_not_called()
            self.at+=timedelta(minutes=1)
            self.store.forecast_quarters.return_value=self.rows[:-1]+[
                seed(ORIGIN-SLOT,temperature_available_at_utc=self.at)]
            self.worker.tick()
            self.assertEqual(self.status.get()["forecast_context_retry"]["gaps"][0]["reasons"],
                             ["NOT_AVAILABLE_AT_DECISION"])
            self.worker.tick() # same minute: no redundant probe
            self.assertEqual(self.store.forecast_quarters.call_count,2)
            evaluate.assert_not_called()
            self.at+=timedelta(minutes=1)
            self.worker.tick()
            self.store.record_forecast.assert_called_once_with(self.report,ORIGIN)
            evaluate.assert_called_once()
            self.assertEqual(self.status.get()["forecast_context_retry"]["trigger"],"SHARED_CONTEXT_READY")
            self.assertEqual([x.args[1] for x in self.store.forecast_quarters.call_args_list],[1,1,1,40])

    def test_recovery_trigger_not_consumed_on_missing_history(self):
        self.store.latest_forecast_batch.return_value["issued_at_utc"]=ORIGIN-SLOT
        self.status.update(recovery_imported={"quarters":4})
        self.worker.recovery_quarters=4
        self.store.forecast_quarters.return_value=self.rows[1:]
        with patch("ems_gpt_hp.learning_app.evaluate_quarterly",return_value=self.report) as evaluate:
            self.worker.tick()
            self.assertEqual(self.worker.forecast_recovery_quarters,0)
            evaluate.assert_not_called()
            self.at+=timedelta(minutes=1)
            self.store.forecast_quarters.return_value=self.rows
            self.worker.tick()
            self.assertEqual(self.worker.forecast_recovery_quarters,4)
            self.store.record_forecast.assert_called_once_with(self.report,ORIGIN)

    def test_restart_counts_only_recoveries_after_latest_complete_issue(self):
        old_origin=ORIGIN-2*SLOT
        self.store.latest_forecast_batch.return_value["issued_at_utc"]=old_origin
        self.store.shared_recovery_counts.side_effect=lambda at,recorded_before=None:{
            "room":0,"outdoor":186 if recorded_before is not None else recovered[0]}
        self.store.forecast_quarters.return_value=self.rows
        self.worker.shared_learning_count=190
        recovered=[186]
        with patch("ems_gpt_hp.learning_app.evaluate_quarterly",return_value=self.report) as evaluate:
            self.worker.tick()
            evaluate.assert_not_called()
            self.assertEqual(self.worker.shared_forecast_count,186)
            self.store.shared_recovery_counts.assert_any_call(self.at,recorded_before=old_origin+SLOT)
            self.worker.shared_checked-=SLOT  # Next scheduled SQL probe.
            recovered[0]=190
            self.worker.tick()
            evaluate.assert_called_once()
            self.assertEqual(self.worker.shared_forecast_count,190)

    def test_restart_restores_watermark_for_exact_archived_batch(self):
        batch_id="ab000000-0000-4000-8000-000000000001"
        self.store.latest_forecast_batch.return_value.update(
            forecast_id=batch_id,issued_at_utc=ORIGIN-SLOT)
        self.store.shared_recovery_counts.return_value={"room":0,"outdoor":190}
        self.store.forecast_quarters.return_value=self.rows
        self.worker.shared_learning_count=190
        self.store.record_forecast.return_value="ab000000-0000-4000-8000-000000000002"
        with TemporaryDirectory() as temp_dir:
            path=Path(temp_dir)/"forecast.json"
            ForecastCheckpoint(path).save(batch_id,186)
            self.worker.forecast_checkpoint=ForecastCheckpoint(path)
            with patch("ems_gpt_hp.learning_app.evaluate_quarterly",return_value=self.report) as evaluate:
                self.worker.tick()
            evaluate.assert_called_once()
            self.store.shared_recovery_counts.assert_called_once_with(self.at)
            self.assertIsNone(self.worker.forecast_checkpoint.load(batch_id))
            self.assertEqual(self.worker.forecast_checkpoint.load(self.store.record_forecast.return_value),190)

    def test_rollover_never_archives_obsolete_origin(self):
        self.store.forecast_quarters.return_value=self.rows[:-1]
        with patch("ems_gpt_hp.learning_app.evaluate_quarterly",return_value=self.report) as evaluate:
            self.worker.tick()
            self.at=ORIGIN+SLOT+timedelta(minutes=3)
            self.status.update(finalized_minute_utc=self.at.isoformat())
            self.store.forecast_quarters.return_value=self.rows[1:]+[seed(ORIGIN)]
            self.worker.tick()
            self.store.record_forecast.assert_called_once_with(self.report,ORIGIN+SLOT)

    def test_before_cutover_does_not_wait_for_core(self):
        from dataclasses import replace
        self.worker.options=replace(self.worker.options,shared_temperature_from=ORIGIN)
        self.store.forecast_quarters.return_value=[]
        with patch("ems_gpt_hp.learning_app.evaluate_quarterly",return_value=self.report):
            self.worker.tick()
            self.store.forecast_quarters.assert_called_once_with(ORIGIN,40)
            self.store.record_forecast.assert_called_once_with(self.report,ORIGIN)

    def test_retry_uses_same_read_for_shared_gate(self):
        self.store.latest_forecast_batch.return_value.update(
            status="INSUFFICIENT_VALID_HISTORY",issued_at_utc=ORIGIN-SLOT)
        self.store.forecast_quarters.return_value=self.rows
        with patch("ems_gpt_hp.learning_app.evaluate_quarterly",return_value=self.report):
            self.worker.tick()
        self.assertEqual([x.args[1] for x in self.store.forecast_quarters.call_args_list],[1,40])
