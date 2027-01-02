from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock, patch
from threading import Event
from types import SimpleNamespace
from ems_gpt_hp.model_shadow import observations, LiveArchive, metrics, ShadowWorker, checked_payload, attach_a
from ems_gpt_hp.weather_research import Observation, issue, _context
from ems_gpt_hp.hourly import Quarter, SLOT, DAY
from ems_gpt_hp.history_seed import LIVE_SOURCE, QUARTER_SOURCE
from ems_gpt_hp.learning_data import aggregate_slot
from ems_gpt_hp.weather_shadow import WeatherSettings, PROVIDER
from test_learning_app import START, minutes
from benchmarks.weather_research import fixture
from hashlib import sha256
import json

class ModelShadow(TestCase):
    def test_live_and_recorder_unit_and_availability(self):
        live=aggregate_slot(minutes(),START)
        live.update(source=LIVE_SOURCE,updated_at_utc=START+SLOT)
        seed=dict(live,source=QUARTER_SOURCE,slot_start_utc=START-SLOT,
                  imported_at_utc=START+DAY)
        seed.pop("co_electric_kwh")
        a,b=observations([seed,live])
        self.assertEqual(a.quarter.electric_kw,b.quarter.electric_kw)
        self.assertEqual(a.available_at,START+DAY+timedelta(minutes=1))
        self.assertIsNone(a.defrost_minutes)
        self.assertEqual(b.available_at,START+SLOT+timedelta(minutes=1))
    def test_partial_and_unknown_never_zero(self):
        live=aggregate_slot(minutes(),START);live.update(source=LIVE_SOURCE,updated_at_utc=START+SLOT)
        self.assertEqual(observations([dict(live,sample_count=14)]),[])
        self.assertEqual(observations([dict(live,co_electric_kwh=None)]),[])
        self.assertEqual(observations([dict(live,co_electric_kwh=0,electric=0)])[0].quarter.electric_kw,0)
    def test_causal_live_decision_and_late_observation(self):
        from dataclasses import replace
        rows,archive=fixture(days=18)
        origin=rows[0].quarter.start+16*DAY
        late=[replace(r,available_at=origin+timedelta(minutes=1)) if r.quarter.start==origin-SLOT else r for r in rows]
        self.assertEqual(issue(late,archive,origin,"synthetic")["reason"],"MISSING_CAUSAL_24H_CONTEXT")
        r=issue(late,archive,origin,"synthetic",decision_at=origin+timedelta(minutes=2),
                historic_decisions={origin-i*DAY:origin-i*DAY for i in range(2,12)})
        self.assertEqual(r["status"],"RESEARCH_FORECAST")
        self.assertEqual(issue(late,archive,origin,"synthetic",decision_at=origin+timedelta(minutes=2),
                              historic_decisions={})["reason"],"INSUFFICIENT_ARCHIVED_ISSUES")
        with self.assertRaises(ValueError):issue(late,archive,origin,"synthetic",decision_at=origin+SLOT)
    def test_weather_archive_explicit_cutoff(self):
        w=Mock();w.select_as_of.return_value=None
        decision=START+timedelta(minutes=2)
        a=LiveArchive(w,WeatherSettings(),{START:decision})
        self.assertIsNone(a.select(START,PROVIDER))
        self.assertEqual(w.select_as_of.call_args.kwargs["decision_at"],decision)
    def test_metrics_matched_matured_and_missing_issues(self):
        s={"start_utc":START.isoformat(),"a_kwh":.5,"weather_kwh":.25,
           "weather_matched_kwh":.3,"weather_defrost_kwh":.25}
        report={"steps":[s]+[dict(s,start_utc=(START+i*SLOT).isoformat()) for i in range(1,192)]}
        obs=[Observation(Quarter(START,1,2),START+SLOT)]
        r=metrics([(START,report),(START,report)],obs,START+2*DAY,{START,START-DAY})
        self.assertEqual(r["issues"],1)
        self.assertEqual(r["b_availability"],.5)
        self.assertEqual(r["horizons"]["all"]["A_B"]["paired_slots"],1)
        self.assertEqual(r["horizons"]["all"]["A_B"]["challenger_mae_kwh"],0)
        self.assertEqual(metrics([(START,report)],obs,START)["horizons"]["all"]["A_B"]["paired_slots"],0)
    def test_streaming_reports_not_retained_and_same_metrics(self):
        import weakref
        class Report(dict):pass
        obs=[Observation(Quarter(START+i*SLOT,1,2),START+(i+1)*SLOT) for i in range(192)]
        def new(origin):
            return Report(steps=[dict(start_utc=(origin+i*SLOT).isoformat(),a_kwh=.5,weather_kwh=.25)
                                 for i in range(192)])
        origins=[START+i*SLOT for i in range(100)]
        refs=[]
        def reports():
            for origin in origins:
                report=new(origin);refs.append(weakref.ref(report))
                self.assertLessEqual(sum(r() is not None for r in refs),2)
                yield origin,report
        cutoff=START+4*DAY
        expected=metrics([(o,new(o)) for o in origins],obs,cutoff)
        self.assertEqual(metrics(reports(),obs,cutoff),expected)
        self.assertTrue(all(r() is None for r in refs))

    def test_humidity_comparison_cohort(self):
        step={"start_utc":START.isoformat(),"weather_kwh":.25,
              "weather_no_humidity_kwh":.5,"weather_absolute_humidity_kwh":.3}
        obs=[Observation(Quarter(START,1,2),START+SLOT)]
        old={"steps":[step]}
        new={**old,"humidity_study_kind":"MATCHED_RH_ABSOLUTE_V1"}
        ab=metrics([(START,new)],obs,START+SLOT)["horizons"]["all"]
        self.assertEqual(ab["NO_RH_B_matched"]["paired_slots"],1)
        self.assertEqual(ab["NO_RH_B_matched"]["challenger_mae_kwh"],0)
        self.assertAlmostEqual(ab["B_ABSOLUTE_RH_matched"]["challenger_mae_kwh"],.05)
        legacy=metrics([(START,old)],obs,START+SLOT)["horizons"]["all"]
        self.assertEqual(legacy["NO_RH_B_matched"]["paired_slots"],0)

    def test_partial_lead_slot_excluded(self):
        step={"start_utc":START.isoformat(),"a_kwh":1,"weather_kwh":1}
        report={"steps":[step],"finished_at_utc":(START+timedelta(minutes=1)).isoformat()}
        obs=[Observation(Quarter(START,2,2),START+SLOT)]
        self.assertEqual(metrics([(START,report)],obs,START+SLOT)["horizons"]["all"]["A_B"]["paired_slots"],0)
    def test_historical_weather_pinned_and_missing_stays_missing(self):
        w=Mock();w.select_as_of.return_value=None
        a=LiveArchive(w,WeatherSettings(),{START:START},{START:None})
        self.assertIsNone(a.select(START,PROVIDER));w.select_as_of.assert_not_called()
        a=LiveArchive(w,WeatherSettings(),{START:START},{START:"a"*64})
        a.select(START,PROVIDER)
        self.assertEqual(w.select_as_of.call_args.kwargs["snapshot_id"],"a"*64)
    def test_immutable_payload_hash(self):
        raw=json.dumps({"steps":[]})
        self.assertEqual(checked_payload({"payload_json":raw,"payload_sha256":sha256(raw.encode()).hexdigest()}),{"steps":[]})
        with self.assertRaises(ValueError):checked_payload({"payload_json":raw,"payload_sha256":"0"*64})
    def test_current_batch_only_and_schema_failure_isolated(self):
        store,weather,archive,status=Mock(),Mock(),Mock(),Mock()
        status.get.return_value={"database":"CONNECTED"}
        store.forecast_view.return_value={"batch":{"forecast_id":"old","issued_at_utc":START-SLOT},"steps":[]}
        store.quarters.return_value=[];store.forecast_quarters.return_value=[]
        archive.batches.return_value=[];archive.eligible_origins.return_value=set();archive.latest.return_value=None;archive.first_origin.return_value=None
        opts=SimpleNamespace(weather=WeatherSettings(),history_days=40)
        worker=ShadowWorker(opts,store,weather,archive,status,Event(),clock=lambda:START)
        worker.tick();archive.append.assert_not_called()
        store.forecast_view.return_value={"batch":{"forecast_id":"new","issued_at_utc":START},"steps":[]}
        archive.exists.side_effect=RuntimeError()
        worker.tick()
        self.assertEqual(status.update.call_args.kwargs["model_shadow"]["state"],"UNAVAILABLE")
    def test_original_a_is_copied_not_reissued(self):
        a={"batch":{"forecast_id":"one","status":"RESEARCH_PARTIAL"},"steps":[{"slot_start_utc":START,"candidate_kwh":0.0}]}
        r=attach_a({"steps":[{"start_utc":START.isoformat()},{"start_utc":(START+SLOT).isoformat()}]},a)
        self.assertEqual([x["a_kwh"] for x in r["steps"]],[0.0,None])

    def test_energy_profile_archives_even_when_weather_variants_are_unavailable(self):
        store,weather,archive,status=Mock(),Mock(),Mock(),Mock()
        status.get.return_value={"database":"CONNECTED"}
        history=store.causal_forecast_history.return_value
        history.pending_latest.return_value=False
        history.rows.return_value=([],{})
        store.forecast_quarters.return_value=[]
        store.forecast_view.return_value={
            "batch":{"forecast_id":"new","issued_at_utc":START,"status":"RESEARCH_COMPLETE"},
            "steps":[{"slot_start_utc":START,"candidate_kwh":.2}]}
        archive.latest.return_value=None
        archive.exists.return_value=False
        archive.first_origin.return_value=None
        archive.batches.return_value=[]
        archive.eligible_origins.return_value=set()
        opts=SimpleNamespace(weather=WeatherSettings(),history_days=40,timezone=timezone.utc)
        worker=ShadowWorker(opts,store,weather,archive,status,Event(),
            clock=lambda:START+timedelta(minutes=1),operation_power=Mock())
        unavailable={"status":"UNAVAILABLE","reason":"INSUFFICIENT_ARCHIVED_ISSUES",
            "steps":[{"start_utc":(START+i*SLOT).isoformat()} for i in range(192)]}
        with patch("ems_gpt_hp.model_shadow.issue",return_value=unavailable), \
                patch("ems_gpt_hp.model_shadow.canonical_actuals",return_value=({}, {}, {})):
            worker.tick()
        report=archive.append.call_args.args[-1]
        self.assertEqual(report["status"],"UNAVAILABLE")
        self.assertEqual(set(report["energy_forecast"]["channels"]),
            {"co_thermal_kwh","dhw_electric_kwh","dhw_thermal_kwh"})
        self.assertEqual(report["steps"][0]["a_kwh"],.2)


class ReadinessTests(TestCase):
    def test_counts_only_qualified_issue_days(self):
        from ems_gpt_hp.model_shadow import readiness
        r=readiness(dict(reason="INSUFFICIENT_ARCHIVED_ISSUES",training_vintages=["a","a","b"],c_plus_training_issue_days=2))
        self.assertEqual(r["bc_missing_issue_days"],4)
        self.assertEqual(r["c_plus_missing_issue_days"],5)
        self.assertIsNone(readiness(dict(reason="MISSING_OR_STALE_WEATHER",training_vintages=[]))["bc_missing_issue_days"])

class HistoricalQualificationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from dataclasses import replace
        cls.rows,cls.archive=fixture(days=18)
        cls.rows=[replace(r,compressor_hz=35,operating_mode="HEAT") for r in cls.rows]
        cls.origin=cls.rows[0].quarter.start+16*DAY
    @classmethod
    def tearDownClass(cls):
        cls.archive.close()

    def run_qualification(self,candidates,rows=None,origin=None):
        from dataclasses import replace
        origin=origin or self.origin
        archive=Mock()
        # A controlled archive supplies one immutable weather series per pin.
        def pinned(t,provider,cutoff,snapshot):
            if snapshot is None:return None
            base,steps=self.archive.select(self.origin,"synthetic")
            from ems_gpt_hp.model_shadow import LiveVintage
            return LiveVintage(snapshot,t-timedelta(minutes=2)),tuple(
                replace(w,start=t+i*SLOT) for i,w in enumerate(steps))
        archive.select.side_effect=lambda t,p:pinned(t,p,t,"current")
        archive.select_recorded.side_effect=pinned
        report=issue(rows or self.rows,archive,origin,"synthetic",historic_candidates=candidates,
                     include_modulation=True)
        return report,archive

    def test_retry_same_origin_and_alternate_emission(self):
        from dataclasses import replace
        first=self.origin-3*DAY
        other=self.origin-4*DAY
        rows=[replace(r,available_at=r.available_at+timedelta(minutes=3))
              if r.quarter.start in (first-SLOT,other-SLOT) else r for r in self.rows]
        candidates=[(first,first,"early","a"),(first,first+timedelta(minutes=4),"late","b"),
                    (other,other,"invalid","c"),(other+SLOT,other+SLOT,"alternative","d")]
        report,archive=self.run_qualification(candidates,rows)
        days={d["day_utc"]:d for d in report["training_qualification"]}
        a,b=days[first.date().isoformat()],days[other.date().isoformat()]
        self.assertEqual(a["b"]["snapshot_id"],"late")
        self.assertEqual(a["b"]["decision_at_utc"],(first+timedelta(minutes=4)).isoformat())
        self.assertEqual(b["b"]["snapshot_id"],"alternative")
        self.assertEqual(a["rejections"]["b:MISSING_CAUSAL_24H_CONTEXT"],1)
        self.assertEqual(report["training_examples_b"],384)
        self.assertEqual(len(report["training_vintages"]),2)
        self.assertFalse(report["actuation"])
        self.assertEqual(report["reason"],"INSUFFICIENT_ARCHIVED_ISSUES")
        self.assertNotIn("early",[c.args[-1] for c in archive.select_recorded.call_args_list])

    def test_actual_utc_day_once_and_immaturity(self):
        t=self.origin-3*DAY
        rows=[(t,t,"a","a"),(t+23*timedelta(hours=1),t+23*timedelta(hours=1),"b","b"),
              (self.origin-DAY,self.origin-DAY,"young","c")]
        report,_=self.run_qualification(rows)
        self.assertEqual(len(report["training_vintages"]),1)
        days={d["day_utc"]:d for d in report["training_qualification"]}
        self.assertEqual(days[t.date().isoformat()]["b"]["snapshot_id"],"a")
        self.assertEqual(days[(self.origin-DAY).date().isoformat()]["b"]["reason"],"IMMATURE_48H")

    def test_missing_pin_not_replaced_and_late_import_not_backdated(self):
        from dataclasses import replace
        t=self.origin-3*DAY
        rows=[replace(r,available_at=t+SLOT) if r.quarter.start==t-SLOT else r for r in self.rows]
        report,archive=self.run_qualification([(t,t+timedelta(minutes=14),"known","a"),
                                (t+DAY,t+DAY,None,"b")],rows)
        days={d["day_utc"]:d for d in report["training_qualification"]}
        self.assertEqual(days[t.date().isoformat()]["b"]["reason"],"MISSING_CAUSAL_24H_CONTEXT")
        self.assertEqual(days[(t+DAY).date().isoformat()]["b"]["reason"],"MISSING_PINNED_WEATHER")
        self.assertEqual(report["training_examples_b"],0)

    def test_recorded_pin_explicit_cutoff(self):
        w=Mock();w.select_as_of.return_value=None
        a=LiveArchive(w,WeatherSettings(),{START:START})
        a.select_recorded(START,PROVIDER,START+timedelta(minutes=4),None)
        w.select_as_of.assert_not_called()
        a.select_recorded(START,PROVIDER,START+timedelta(minutes=4),"pin")
        self.assertEqual(w.select_as_of.call_args.kwargs["snapshot_id"],"pin")
        self.assertEqual(w.select_as_of.call_args.kwargs["decision_at"],START+timedelta(minutes=4))

    def test_model_specific_fallback_keeps_matched_labels(self):
        from unittest.mock import patch
        from ems_gpt_hp.weather_research import _duty
        from ems_gpt_hp.modulation_research import profile
        from dataclasses import replace
        t=self.origin-3*DAY
        later=t+SLOT
        last=t+2*SLOT
        # B first, C second, C+ third: earlier no C duty; second no
        # recent frequency; third supports both. No outcome-based ranking.
        def duty(history,cutoff):
            return {} if cutoff==t else _duty(history,cutoff)
        def mod(history,origin,cutoff):
            actual=profile(history,origin,cutoff)
            return replace(actual,recent_hz=None) if cutoff==later else actual
        with patch("ems_gpt_hp.weather_research._duty",side_effect=duty), \
             patch("ems_gpt_hp.weather_research.profile",side_effect=mod):
            report,_=self.run_qualification([(t,t,"first","a"),(later,later,"second","b"),(last,last,"third","c")])
        r=next(d for d in report["training_qualification"] if d["day_utc"]==t.date().isoformat())
        self.assertEqual(r["b"]["snapshot_id"],"first")
        self.assertEqual(r["c"]["snapshot_id"],"second")
        self.assertEqual(r["c_plus"]["snapshot_id"],"third")
        self.assertGreater(r["c_plus"]["examples"],0)
        self.assertEqual(report["c_plus_training_examples"],r["c_plus"]["examples"])
        self.assertEqual(report["c_plus_training_issue_days"],1)

    def test_store_preserves_all_decisions_at_same_origin(self):
        from ems_gpt_hp.model_shadow import ShadowStore
        from unittest.mock import MagicMock
        store=Mock(spec=ShadowStore)
        conn=MagicMock()
        store.connection.return_value.__enter__=Mock(return_value=conn)
        store.connection.return_value.__exit__=Mock(return_value=False)
        cursor=conn.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value=[
            dict(origin_utc=START,decision_at_utc=START+timedelta(minutes=1),weather_snapshot_id=None,forecast_id="a"),
            dict(origin_utc=START,decision_at_utc=START+timedelta(minutes=4),weather_snapshot_id="pin",forecast_id="b")]
        rows=ShadowStore.decision_candidates(store,"site",START+DAY)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[1],(START,START+timedelta(minutes=4),"pin","b"))
        self.assertIn("ORDER BY origin_utc,decision_at_utc,forecast_id",cursor.execute.call_args.args[0])
