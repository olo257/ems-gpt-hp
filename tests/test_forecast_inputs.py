from datetime import datetime, timezone, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch
from threading import Event
from types import SimpleNamespace
from pathlib import Path
from ems_gpt_hp.forecast_inputs import A_MODEL_KIND, INPUT_CONTRACT, normalize, select_rows, inputs, quality
from ems_gpt_hp.history_seed import LIVE_SOURCE, QUARTER_SOURCE, FLAG_BRIDGED_SOURCE, HOUR_SOURCE
from ems_gpt_hp.hourly import SLOT
from ems_gpt_hp.learning_service import evaluate_quarterly
from ems_gpt_hp.model_shadow import observations, attach_a, ShadowWorker
from ems_gpt_hp.weather_shadow import WeatherSettings
from ems_gpt_hp.learning_app import ResearchWorker

END=datetime(2026,1,20,tzinfo=timezone.utc)
START=END-SLOT

def live(t=START, **changes):
    return dict(dict(slot_start_utc=t,source=LIVE_SOURCE,sample_count=15,expected_samples=15,
                     electric=2.,co_electric_kwh=.5,outdoor=-3.,heat=4.,co_thermal_kwh=1.,
                     dhw=0.,dhw_electric_kwh=0.,cool=0.,cool_electric_kwh=0.,
                     updated_at_utc=t+SLOT,rh=80.,defrost_sample_minutes=0),**changes)

def seed(t=START, **changes):
    return dict(dict(slot_start_utc=t,source=QUARTER_SOURCE,electric=2.,outdoor=-3.,
                     heat=4.,dhw=0.,cool=0.,imported_at_utc=t+SLOT,rh=80.),**changes)

class Normalization(TestCase):
    def test_equal_source_units(self):
        for row in (live(),seed(),seed(source=FLAG_BRIDGED_SOURCE)):
            n=normalize(row)
            self.assertEqual((n.quarter.electric_kw,n.quarter.heat_kw,n.quarter.dhw_kw),(2,4,0))
            self.assertTrue(n.paired)
    def test_measured_zero(self):
        for row in (live(electric=0,co_electric_kwh=0),seed(electric=0)):
            self.assertEqual(normalize(row).quarter.electric_kw,0)
    def test_missing_is_not_zero(self):
        self.assertIsNone(normalize(seed(electric=None)).quarter.electric_kw)
        self.assertIsNone(normalize(live(co_electric_kwh=None)).quarter.electric_kw)
    def test_unrelated_channel_does_not_remove_co(self):
        self.assertTrue(normalize(seed(mode="UNKNOWN",heat=None,dhw=None)).paired)
        self.assertTrue(normalize(live(mode="UNKNOWN",rh=None,heat=None)).paired)
    def test_incomplete_minute_count(self):
        for row in (live(sample_count=14),live(expected_samples=14)):
            self.assertFalse(normalize(row).paired)
            self.assertEqual(observations([row]),[])
    def test_unknown_or_hourly_source(self):
        for src in (None,"garbage",HOUR_SOURCE):
            self.assertIsNone(normalize(seed(source=src)).quarter.electric_kw)
    def test_conflicting_units(self):
        self.assertEqual(normalize(live(co_electric_kwh=2)).co_quality,"UNIT_CONFLICT")
        self.assertIsNone(normalize(live(co_electric_kwh=2)).quarter.electric_kw)
    def test_bad_values_are_local(self):
        for v in (float("nan"),float("inf"),-1,31,True,"2"):
            n=normalize(seed(electric=v))
            self.assertIsNone(n.quarter.electric_kw)
            self.assertEqual(n.quarter.outdoor_c,-3)
    def test_temperature_unchanged_is_valid(self):
        r=evaluate_quarterly([seed(END-i*SLOT) for i in range(1344,0,-1)],END)
        self.assertEqual(r["input_quality"]["paired_slots"],1344)
        self.assertEqual(r["input_quality"]["a"]["context_paired_slots"],96)
        self.assertEqual(r["status"],"RESEARCH_COMPLETE")
    def test_row_selection_complete_pair_beats_ancillary(self):
        chosen=select_rows([live(heat=None,mode="UNKNOWN")],[seed()],[])
        self.assertEqual(chosen[0]["source"],LIVE_SOURCE)
    def test_recovery_beats_partial_seed_without_mixing(self):
        initial=seed(electric=None,outdoor=10)
        recovered=seed(electric=3,outdoor=-2)
        chosen=select_rows([], [initial], [recovered])
        self.assertEqual(chosen,[recovered])
        self.assertEqual(initial["outdoor"],10)
    def test_no_mix_disjoint_rows(self):
        a,b=live(outdoor=None),seed(electric=None)
        chosen=select_rows([a],[b],[])
        self.assertEqual(chosen[0]["source"],LIVE_SOURCE)
        self.assertIsNone(chosen[0]["outdoor"])
    def test_original_seed_wins_equal_complete_recovery(self):
        a,b=seed(electric=2),seed(electric=3)
        self.assertEqual(select_rows([], [a], [b]),[a])
    def test_late_recorder_never_backdated(self):
        row=seed(imported_at_utc=END+timedelta(days=1),defrost_sample_minutes=0)
        obs=observations([row])[0]
        self.assertGreater(obs.available_at,END)
        self.assertIsNone(obs.defrost_minutes)
        q=quality(inputs([row],END),END)
        self.assertEqual(q["b"]["causal_paired_slots"],0)
    def test_missing_timestamp_not_fabricated(self):
        row=seed(imported_at_utc=None)
        self.assertTrue(normalize(row).paired)
        self.assertEqual(observations([row]),[])
    def test_actual_co_label_does_not_require_weather(self):
        obs=observations([live(outdoor=None)])[0]
        self.assertEqual(obs.quarter.electric_kw,2)
        self.assertIsNone(obs.quarter.outdoor_c)
    def test_duty_unknown_distinct_from_zero(self):
        for change,duty in [({},0),({"defrost_sample_minutes":None},None),
                            ({"defrost_sample_minutes":16},None),({"defrost_sample_minutes":True},None)]:
            self.assertEqual(observations([live(**change)])[0].defrost_minutes,duty)
    def test_future_and_duplicate(self):
        self.assertEqual(inputs([live(END)],END),[])
        with self.assertRaises(ValueError):inputs([live(),seed()],END)
    def test_count_real_pairs_not_existing_rows(self):
        rows=[seed(END-i*SLOT,electric=None if i==200 else 2) for i in range(1344,0,-1)]
        r=evaluate_quarterly(rows,END)
        self.assertEqual(r["status"],"INSUFFICIENT_HISTORY")
        self.assertEqual(r["input_quality"]["paired_slots"],1343)
    def test_quality_by_model(self):
        values=inputs([live(),seed(START-SLOT)],END)
        q=quality(values,END,END+timedelta(minutes=2),days=40)
        self.assertEqual(q["missing_rows"],3838)
        self.assertEqual(q["a"]["context_paired_slots"],2)
        self.assertEqual(q["b"]["causal_paired_slots"],2)
        self.assertEqual(q["c"]["known_humidity_and_duty_slots"],1)
        self.assertEqual(q["c"]["known_zero_duty_slots"],1)
    def test_a_batch_identity_not_rewritten(self):
        self.assertEqual(evaluate_quarterly([],END)["model_kind"],A_MODEL_KIND)
        a={"batch":{"forecast_id":"old","status":"RESEARCH_COMPLETE","model_kind":"QUARTER_HOUR_CO_0.3"},
           "steps":[{"slot_start_utc":END,"candidate_kwh":0}]}
        result=attach_a({"steps":[{"start_utc":END.isoformat()}]},a)
        self.assertEqual(result["a_model_kind"],"QUARTER_HOUR_CO_0.3")
        self.assertEqual(result["steps"][0]["a_kwh"],0)
    def test_old_shadow_issues_not_mixed_with_new(self):
        store,weather,archive,status=Mock(),Mock(),Mock(),Mock()
        status.get.return_value={"database":"CONNECTED"}
        store.forecast_view.return_value={"batch":None,"steps":[]}
        store.forecast_quarters.return_value=[]
        archive.latest.return_value=None;archive.eligible_origins.return_value=set()
        archive.first_origin.return_value=END-timedelta(days=1)
        archive.batches.return_value=[(END-2*SLOT,{"steps":[]}),
            (END-SLOT,{"steps":[],"input_contract":INPUT_CONTRACT,"a_model_kind":A_MODEL_KIND})]
        ShadowWorker(SimpleNamespace(weather=WeatherSettings(),history_days=40),
                     store,weather,archive,status,Event(),clock=lambda:END).tick()
        m=status.update.call_args.kwargs["model_shadow"]["metrics"]
        self.assertEqual(m["issues"],1)
        self.assertEqual(m["excluded_legacy_issues"],1)
        self.assertEqual(m["promotion"],"NOT_AUTHORIZED")
    def test_migration_defers_same_origin_and_retries_next(self):
        store,status=Mock(),Mock()
        status.get.return_value={"database":"CONNECTED","finalized_minute_utc":END}
        store.materialize.return_value={"caught_up":True}
        store.latest_run.return_value={"finished_at_utc":END,"status":"RESEARCH_COMPLETE"}
        store.seed_counts.return_value={}
        store.forecast_quarters.return_value=[]
        store.latest_forecast_batch.return_value={"issued_at_utc":END,"status":"RESEARCH_COMPLETE",
                                                 "model_kind":"QUARTER_HOUR_CO_0.3"}
        opts=SimpleNamespace(timezone=timezone.utc,history_days=40,
                             learning_interval_hours=24,forecast_interval_hours=6)
        clock=Mock(return_value=END)
        w=ResearchWorker(opts,store,status,Event(),clock=clock)
        w.tick()
        store.record_forecast.assert_not_called()
        clock.return_value=END+SLOT
        status.get.return_value["finalized_minute_utc"]=END+SLOT
        w.tick()
        store.record_forecast.assert_called_once()
        self.assertEqual(store.record_forecast.call_args.args[0]["model_kind"],A_MODEL_KIND)
