from dataclasses import replace
from datetime import datetime, timezone, timedelta
from unittest import TestCase
from unittest.mock import patch
from ems_gpt_hp.hourly import Quarter, SLOT, DAY
from ems_gpt_hp.weather_research import Observation, Weather, issue
from ems_gpt_hp.modulation_research import (MODEL_KIND, MIN_RECENT, Study,
    profile, feature, known_frequency, EMPTY_STEP, frost_bin, temperature_bin)
from ems_gpt_hp.forecast_inputs import A_MODEL_KIND, INPUT_CONTRACT, normalize, inputs, quality
from ems_gpt_hp.model_shadow import observations, metrics
from test_forecast_inputs import live, seed
from benchmarks.modulation_research import modulated_fixture

END=datetime(2026,1,20,tzinfo=timezone.utc)

def observation(t,mode="HEAT",hz=40.,duty=0,rh=80.,temp=2.,available=None):
    return Observation(Quarter(t,1.,temp),available or t+SLOT,rh,duty,None,hz,mode)

def history(mode="HEAT",hz=40.,duty=0,rh=80.,temp=2.):
    return {t:observation(t,mode,hz,duty,rh,temp) for t in
            [END-i*SLOT-j*DAY for j in (0,1,2) for i in range(1,25)]}

def weather(t=END,temp=2.,rh=80.):
    return Weather(t,temp,rh,0.,2.)

class Inputs(TestCase):
    def test_contract_unchanged(self):
        self.assertEqual(A_MODEL_KIND,"QUARTER_HOUR_CO_0.5.2")
        self.assertEqual(INPUT_CONTRACT,"CO_INPUT_V2")
    def test_live_and_recorder_hz(self):
        for row in (live(freq=35,mode="HEAT"),seed(freq=35,mode="HEAT")):
            n=normalize(row)
            self.assertEqual(n.compressor_hz,35.)
            self.assertEqual(n.operating_mode,"HEAT")
            self.assertEqual(observations([row])[0].compressor_hz,35.)
    def test_incomplete_live_not_frequency(self):
        n=normalize(live(freq=35,mode="HEAT",sample_count=14))
        self.assertIsNone(n.compressor_hz);self.assertIsNone(n.operating_mode)
    def test_recorder_never_defrost_minutes(self):
        self.assertIsNone(normalize(seed(freq=25,mode="DEFROST",defrost_sample_minutes=7)).defrost_minutes)
    def test_frequency_range(self):
        for value in (None,-1,151,float("nan"),True,"35"):
            self.assertIsNone(normalize(live(freq=value,mode="HEAT")).compressor_hz)
    def test_quality_keeps_idle_distinct_from_unknown(self):
        from test_forecast_inputs import END as INPUT_END
        rows=[live(freq=0,mode="IDLE"),seed(INPUT_END-2*SLOT,freq=0,mode="UNKNOWN")]
        q=quality(inputs(rows,INPUT_END),INPUT_END,INPUT_END+timedelta(minutes=2))
        self.assertEqual(q["c_plus"]["known_co_frequency_slots"],1)
        self.assertEqual(q["c_plus"]["known_idle_frequency_slots"],1)
    def test_only_confirmed_heat_or_idle(self):
        for mode in ("UNKNOWN","MIXED","AUX","DHW","COOL","DEFROST",None):
            self.assertIsNone(known_frequency(mode,40))
            self.assertIsNone(known_frequency(mode,0))
        self.assertIsNone(known_frequency("HEAT",0))
        self.assertIsNone(known_frequency("IDLE",10))
        self.assertIsNone(known_frequency("IDLE",False))
        self.assertEqual(known_frequency("HEAT",40),40)
        self.assertEqual(known_frequency("IDLE",0),0)
    def test_invalid_observation_frequency(self):
        for value in (-1,151,float("nan"),True):
            with self.assertRaises(ValueError):observation(END-SLOT,hz=value)

class Profiles(TestCase):
    def test_weather_support_and_recent(self):
        p=profile(history(),END,END)
        self.assertTrue(p.context_ready)
        self.assertEqual(p.frequency[temperature_bin(2.)].slots,72)
        self.assertEqual(p.frequency[temperature_bin(2.)].mean_hz,40.)
        self.assertEqual(p.recent_frequency_slots,24)
        self.assertEqual(p.recent_defrost_slots,24)
    def test_confirmed_zero_risk_and_zero_hz(self):
        p=profile(history(mode="IDLE",hz=0),END,END)
        d=p.frost[frost_bin(2.,80.)]
        self.assertEqual((d.probability,d.fraction),(0.,0.))
        f=feature(p,weather(),0,0.)
        self.assertEqual(f,(0.,0.,1.,0.,0.))
    def test_probability_distinct_from_duty(self):
        rows=history()
        t=END-SLOT;rows[t]=replace(rows[t],defrost_minutes=15,operating_mode="DEFROST")
        p=profile(rows,END,END)
        self.assertAlmostEqual(p.frost[frost_bin(2.,80.)].probability,1/72)
        self.assertAlmostEqual(p.frost[frost_bin(2.,80.)].fraction,1/72)
        rows[t]=replace(rows[t],defrost_minutes=5)
        p=profile(rows,END,END)
        self.assertAlmostEqual(p.frost[frost_bin(2.,80.)].fraction,1/216)
        self.assertAlmostEqual(p.frost[frost_bin(2.,80.)].probability,1/72)
    def test_one_day_bin_is_not_supported(self):
        p=profile({t:observation(t) for t in [END-i*SLOT for i in range(1,25)]},END,END)
        # 24 observations but all same UTC date.
        self.assertEqual(p.frequency,{})
        self.assertEqual(p.frost,{})
    def test_late_import_and_future_excluded(self):
        rows=history();reference=profile(rows,END,END)
        rows[END]=observation(END,hz=90)
        rows[END-3*DAY]=observation(END-3*DAY,hz=90,available=END+DAY)
        self.assertEqual(profile(rows,END,END),reference)
    def test_current_cutoff_not_historic_cutoff(self):
        rows=history();t=END-SLOT
        rows[t]=replace(rows[t],available_at=END+timedelta(minutes=1))
        self.assertEqual(profile(rows,END,END).recent_frequency_slots,23)
        self.assertEqual(profile(rows,END,END+timedelta(minutes=2)).recent_frequency_slots,24)
    def test_unknown_defrost_not_zero(self):
        p=profile(history(duty=None),END,END)
        self.assertFalse(p.context_ready)
        self.assertEqual(p.frost,{})
        self.assertIsNone(feature(p,weather(),0,0.))
    def test_unknown_mode_is_not_idle(self):
        p=profile(history(mode="UNKNOWN",hz=0),END,END)
        self.assertEqual(p.frequency,{})
        self.assertFalse(p.context_ready)
    def test_missing_recent_frequency_gate(self):
        rows=history()
        for i in range(1,10):
            t=END-i*SLOT;rows[t]=replace(rows[t],compressor_hz=None)
        p=profile(rows,END,END)
        self.assertEqual(p.recent_frequency_slots,MIN_RECENT-1)
        self.assertIsNone(feature(p,weather(),0,0.))
    def test_unsupported_weather_bin_no_extrapolation(self):
        p=profile(history(),END,END)
        self.assertIsNone(feature(p,weather(temp=-20),0,0.))
        self.assertIsNone(feature(p,weather(rh=30),0,0.))
        self.assertIsNone(feature(p,weather(),0,None))
    def test_recency_half_life(self):
        rows=history()
        for i in range(1,25):
            t=END-i*SLOT;rows[t]=replace(rows[t],compressor_hz=70,defrost_minutes=3)
        p=profile(rows,END,END)
        near=feature(p,weather(),0,.07);later=feature(p,weather(),24,.07)
        self.assertAlmostEqual(later[3],near[3]/2)
        self.assertAlmostEqual(later[4],near[4]/2)
        self.assertEqual(near[:3],later[:3])

class MatchedStudy(TestCase):
    def test_matched_train_exact_same_targets(self):
        s=Study();p=profile(history(),END,END)
        s.add(p,weather(),0,0.,(1.,2.,3.),1.4,END,"vintage")
        self.assertEqual(s.x[0],s.xc[0][:len(s.x[0])])
        self.assertEqual(s.y,[1.4])
        self.assertEqual(s.targets,{END})
        self.assertEqual(s.prepare(p),"INSUFFICIENT_MATCHED_ISSUE_DAYS")
    def test_duplicate_windows_do_not_create_unique_labels(self):
        s=Study();p=profile(history(),END,END)
        for day in range(8):
            for _ in range(100):
                s.add(p,weather(),0,0.,(1.,2.,3.),1.,END-day*DAY,str(day))
        self.assertEqual(len(s.y),800)
        self.assertEqual(len(s.targets),1)
        self.assertEqual(s.prepare(p),"INSUFFICIENT_MATCHED_TRAINING")
    def test_missing_bins_return_all_null_fields(self):
        s=Study();s.current=profile(history(),END,END)
        self.assertEqual(s.step(weather(temp=-30),0,0.,(1.,2.,3.),lambda *_:1.),EMPTY_STEP)
    def test_metrics_conservatively_excludes_legacy_unmatched_and_partial(self):
        step=dict(start_utc=END.isoformat(),weather_defrost_kwh=.35,
                  c_plus_c_matched_kwh=.3,c_plus_kwh=.25)
        old={"steps":[step]}
        candidate={"steps":[step],"c_plus_model_kind":MODEL_KIND}
        o=observation(END)
        # Power 1 kW -> .25 kWh measured.
        self.assertEqual(metrics([(END,old)], [o], END+DAY*2)["horizons"]["all"]["C_C_PLUS_matched"]["paired_slots"],0)
        m=metrics([(END,candidate)], [o], END+DAY*2)
        d=m["horizons"]["all"]["C_C_PLUS_matched"]
        self.assertEqual(d["paired_slots"],1)
        self.assertAlmostEqual(d["base_mae_kwh"],.05)
        self.assertEqual(d["challenger_mae_kwh"],0)
        self.assertEqual(m["c_plus"]["matured_issues"],1)
        self.assertEqual(m["c_plus"]["promotion"],"NOT_AUTHORIZED")
    def test_metrics_unavailable_or_partial_lead_excluded(self):
        r={"steps":[dict(start_utc=END.isoformat(),c_plus_c_matched_kwh=.3,c_plus_kwh=.25)],
           "c_plus_model_kind":MODEL_KIND,"finished_at_utc":(END+timedelta(minutes=1)).isoformat()}
        self.assertEqual(metrics([(END,r)],[observation(END)],END+DAY*2)["horizons"]["all"]["C_C_PLUS_matched"]["paired_slots"],0)

class Issuance(TestCase):
    @classmethod
    def setUpClass(cls):
        from benchmarks.weather_research import START
        cls.rows,cls.archive=modulated_fixture("persistent_modulation",days=24)
        cls.origin=START+21*DAY
        cls.old=issue(cls.rows,cls.archive,cls.origin,"synthetic")
        cls.new=issue(cls.rows,cls.archive,cls.origin,"synthetic",include_modulation=True)
    @classmethod
    def tearDownClass(cls):
        cls.archive.close()
    def test_original_b_c_preserved(self):
        for step,new in zip(self.old["steps"],self.new["steps"]):
            self.assertEqual(step,{k:new[k] for k in step})
        self.assertEqual({k:v for k,v in self.old.items() if k!="steps"},
                         {k:self.new[k] for k in self.old if k!="steps"})
        self.assertEqual(len(self.new["steps"]),192)
        self.assertGreater(self.new["c_plus_available_slots"],0)
        self.assertEqual(self.new["c_plus_model_kind"],MODEL_KIND)
        self.assertFalse(self.new["actuation"])
    def test_forecast_c_plus_has_matched_baseline(self):
        for s in self.new["steps"]:
            self.assertEqual(s["c_plus_kwh"] is None,s["c_plus_c_matched_kwh"] is None)
            if s["c_plus_kwh"] is not None:
                self.assertGreaterEqual(s["c_plus_kwh"],0)
                self.assertIsNotNone(s["weather_defrost_kwh"])
                self.assertTrue(0<=s["c_plus_expected_defrost_probability"]<=1)
                self.assertTrue(0<=s["c_plus_expected_defrost_minutes"]<=15)
    def test_future_actual_hz_and_defrost_no_effect(self):
        changed=[replace(r,compressor_hz=150.,operating_mode="HEAT",defrost_minutes=15,
                         quarter=replace(r.quarter,electric_kw=20.))
                 if r.quarter.start>=self.origin else r for r in self.rows]
        self.assertEqual(issue(changed,self.archive,self.origin,"synthetic",include_modulation=True),self.new)
    def test_no_frequency_still_preserves_original_c(self):
        r=issue([replace(r,compressor_hz=None) for r in self.rows],self.archive,self.origin,
                "synthetic",include_modulation=True)
        self.assertEqual(r["c_plus_available_slots"],0)
        self.assertEqual(r["c_plus_reason"],"INSUFFICIENT_RECENT_MODULATION_OR_DEFROST")
        self.assertEqual([x["weather_defrost_kwh"] for x in r["steps"]],
                         [x["weather_defrost_kwh"] for x in self.old["steps"]])
    def test_no_weather_no_partial_prediction(self):
        r=issue(self.rows,self.archive,self.origin,"absent",include_modulation=True)
        self.assertEqual(r["c_plus_reason"],"MISSING_OR_STALE_WEATHER")
        self.assertTrue(all(s["c_plus_kwh"] is None for s in r["steps"]))
    def test_optional_failure_does_not_break_b_c(self):
        with patch("ems_gpt_hp.weather_research.profile",side_effect=RuntimeError("test")):
            r=issue(self.rows,self.archive,self.origin,"synthetic",include_modulation=True)
        self.assertEqual(r["c_plus_reason"],"MODULATION_RESEARCH_FAILED")
        self.assertEqual(r["c_plus_available_slots"],0)
        self.assertTrue(all({k:ns[k] for k in os}==os for os,ns in zip(self.old["steps"],r["steps"])))

class ShadowIntegration(TestCase):
    def test_worker_archives_c_plus_with_original_a_id(self):
        from unittest.mock import Mock
        from threading import Event
        from types import SimpleNamespace
        from ems_gpt_hp.model_shadow import ShadowWorker
        from ems_gpt_hp.weather_shadow import WeatherSettings
        store,weather_store,archive,status=Mock(),Mock(),Mock(),Mock()
        status.get.return_value={"database":"CONNECTED"}
        store.forecast_view.return_value={"batch":{"forecast_id":"a-original","issued_at_utc":END,
                                                     "status":"INSUFFICIENT_HISTORY","model_kind":A_MODEL_KIND},
                                         "steps":[]}
        store.forecast_quarters.return_value=[]
        from ems_gpt_hp.causal_history import CausalHistory
        store.causal_forecast_history.return_value=CausalHistory([],[],[],{},[],None,(None,None))
        archive.decision_candidates.return_value=[]
        archive.latest.return_value=None;archive.exists.return_value=False
        archive.decisions.return_value={};archive.batches.return_value=[]
        archive.first_origin.return_value=None;archive.eligible_origins.return_value=set()
        weather_store.select_as_of.return_value=None
        worker=ShadowWorker(SimpleNamespace(weather=WeatherSettings(),history_days=40),
                            store,weather_store,archive,status,Event(),clock=lambda:END)
        worker.tick()
        archive.append.assert_called_once()
        report=archive.append.call_args.args[-1]
        self.assertEqual(report["a_forecast_id"],"a-original")
        self.assertEqual(report["a_model_kind"],A_MODEL_KIND)
        self.assertEqual(report["input_contract"],INPUT_CONTRACT)
        self.assertEqual(report["c_plus_model_kind"],MODEL_KIND)
        self.assertEqual(report["c_plus_reason"],"MISSING_OR_STALE_WEATHER")
        self.assertEqual(len(report["steps"]),192)
        self.assertTrue(all(x["c_plus_kwh"] is None for x in report["steps"]))
        self.assertFalse(report["actuation"])
