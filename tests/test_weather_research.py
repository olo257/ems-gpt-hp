from dataclasses import replace
from datetime import datetime, timezone, timedelta
import unittest

from ems_gpt_hp.hourly import Quarter, SLOT, DAY
from ems_gpt_hp.weather_research import (Weather, Vintage, Observation, WeatherArchive,
    issue, _history, _context, _duty, defrost_diagnostic, conditional_cop, humidity_features)
from ems_gpt_hp.hybrid import Hybrid
from benchmarks.weather_research import fixture

START=datetime(2026,1,1,tzinfo=timezone.utc)

def vintage(start=START, receipt=None, run="run", provider="test", temp=2, n=192, issued=None):
    return Vintage(provider,run,issued or start-timedelta(hours=1),
        receipt or start-timedelta(minutes=1),
        tuple(Weather(start+i*SLOT,temp,85,0,3) for i in range(n)))

class ArchiveTests(unittest.TestCase):
    def setUp(self): self.db=WeatherArchive()
    def tearDown(self): self.db.close()
    def test_roundtrip(self):
        v=vintage();self.assertEqual(Vintage.decode(v.payload()),v)
    def test_idempotent(self):
        v=vintage();self.assertEqual(self.db.append(v),self.db.append(v))
        self.assertEqual(len(self.db),1)
    def test_later_receipt_not_eligible(self):
        a=vintage(run="a");b=vintage(receipt=START+SLOT,run="b",temp=-5)
        self.db.append(a);self.db.append(b)
        self.assertEqual(self.db.select(START,"test")[0],a)
    def test_latest_available_run(self):
        a=vintage(run="a",issued=START-timedelta(hours=4))
        b=vintage(run="b")
        self.db.append(a);self.db.append(b)
        self.assertEqual(self.db.select(START,"test")[0],b)
    def test_new_retrieval_immutable(self):
        a=vintage();b=vintage(receipt=START,temp=-6)
        self.db.append(a);self.db.append(b)
        self.assertEqual(len(self.db),2)
        self.assertEqual(self.db.select(START,"test")[0],b)
    def test_conflicting_same_receipt_rejected(self):
        self.db.append(vintage())
        with self.assertRaises(ValueError): self.db.append(vintage(temp=-5))
    def test_outdated_run(self):
        self.db.append(vintage(issued=START-timedelta(hours=13)))
        self.assertIsNone(self.db.select(START,"test"))
    def test_provider_isolation(self):
        self.db.append(vintage())
        self.assertIsNone(self.db.select(START,"different"))
    def test_exact_coverage(self):
        self.db.append(vintage())
        self.assertIsNone(self.db.select(START+SLOT,"test"))
    def test_offset_full_coverage(self):
        v=vintage(start=START-SLOT,n=193)
        self.db.append(v)
        self.assertEqual(self.db.select(START,"test")[1][0].start,START)
    def test_naive_rejected(self):
        with self.assertRaises(ValueError): Weather(START.replace(tzinfo=None),2,85,0,3)
    def test_ranges(self):
        for args in [(200,85,0,3),(2,101,0,3),(2,85,-1,3),(2,85,0,float("nan"))]:
            with self.subTest(args=args), self.assertRaises(ValueError): Weather(START,*args)
    def test_grid(self):
        v=vintage()
        with self.assertRaises(ValueError): replace(v,rows=v.rows[:-2]+v.rows[-1:]*2)
    def test_future_issue(self):
        with self.assertRaises(ValueError): vintage(issued=START+SLOT)
    def test_synthetic_fixture_preserves_original(self):
        a=vintage();self.db.append(a)
        with self.assertRaises(ValueError):self.db.append(vintage(temp=-20))
        self.assertEqual(self.db.select(START,"test")[0],a)

class CausalityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows,cls.archive=fixture(days=18)
        cls.origin=START+16*DAY
        cls.reference=issue(cls.rows,cls.archive,cls.origin,"synthetic")
    @classmethod
    def tearDownClass(cls): cls.archive.close()
    def test_humidity_features(self):
        dew,absolute=humidity_features(5,95.7)
        self.assertAlmostEqual(dew,4.37,places=1)
        self.assertAlmostEqual(absolute,6.50,places=1)
        self.assertEqual(humidity_features(5,0),(None,0))
        dew,_=humidity_features(-5,100)
        self.assertAlmostEqual(dew,-5)

    def test_matched_weather_ablation(self):
        self.assertEqual(self.reference["humidity_study_kind"],"MATCHED_RH_ABSOLUTE_V1")
        for r in self.reference["steps"]:
            self.assertGreaterEqual(r["weather_no_humidity_kwh"],0)
            self.assertGreaterEqual(r["weather_absolute_humidity_kwh"],0)
            self.assertTrue(0<=r["forecast_rh_pct"]<=100)
            self.assertGreaterEqual(r["forecast_absolute_humidity_g_m3"],0)

    def test_192_aligned(self):
        r=self.reference
        self.assertEqual(r["status"],"RESEARCH_FORECAST")
        self.assertEqual(len(r["steps"]),192)
        self.assertEqual(r["steps"][-1]["start_utc"],(self.origin+191*SLOT).isoformat())
        self.assertTrue(all(x["weather_kwh"]>=0 for x in r["steps"]))
        self.assertFalse(r["actuation"])
    def test_future_measurements_do_not_change_forecast(self):
        changed=[replace(r,quarter=replace(r.quarter,electric_kw=20, outdoor_c=-40))
                 if r.quarter.start>=self.origin else r for r in self.rows]
        self.assertEqual(issue(changed,self.archive,self.origin,"synthetic"),self.reference)
    def test_late_recovery_no_lookahead(self):
        prior=self.origin-SLOT
        changed=[replace(r,available_at=self.origin+DAY) if r.quarter.start==prior else r for r in self.rows]
        self.assertEqual(issue(changed,self.archive,self.origin,"synthetic")["reason"],
                         "MISSING_CAUSAL_24H_CONTEXT")
    def test_future_weather_does_not_change_forecast(self):
        v=vintage(self.origin,receipt=self.origin+SLOT,provider="synthetic",temp=-20)
        self.archive.append(v)
        self.assertEqual(issue(self.rows,self.archive,self.origin,"synthetic"),self.reference)
    def test_missing_weather(self):
        r=issue(self.rows,self.archive,self.origin,"missing")
        self.assertEqual(r["reason"],"MISSING_OR_STALE_WEATHER")
        self.assertTrue(all(s["weather_kwh"] is None for s in r["steps"]))
    def test_zero_is_not_missing(self):
        r=[Observation(Quarter(START+i*SLOT,0,2),START+(i+1)*SLOT) for i in range(96)]
        self.assertEqual(_context(_history(r,START+DAY),START+DAY),(0,2,2))
    def test_unknown_defrost_not_zero(self):
        q=Quarter(START,1,2)
        r=Observation(q,START+SLOT,85,None)
        self.assertEqual(_duty(_history([r],START+SLOT),START+SLOT),{})
        self.assertEqual(defrost_diagnostic([r],START+SLOT)["missing_defrost_quarters"],1)
    def test_defrost_proxy_not_loss(self):
        q=Quarter(START,1,2)
        r=Observation(q,START+SLOT,85,10,-2)
        d=defrost_diagnostic([r],START+SLOT)
        self.assertEqual(d["known_negative_net_proxy_kwh"],.5)
        self.assertIsNone(d["defrost_energy_loss_kwh"])
    def test_unfinalized_quarter(self):
        with self.assertRaises(ValueError): Observation(Quarter(START,1,2),START)
    def test_duplicate_rejected(self):
        r=Observation(Quarter(START,1,2),START+SLOT)
        with self.assertRaises(ValueError): _history([r,r],START+DAY)
    def test_missing_defrost_covariate(self):
        rows=[replace(r,defrost_minutes=None) for r in self.rows]
        r=issue(rows,self.archive,self.origin,"synthetic")
        self.assertEqual(r["status"],"RESEARCH_FORECAST")
        self.assertTrue(all(x["weather_defrost_kwh"] is None for x in r["steps"]))

class COPTests(unittest.TestCase):
    def model(self):
        return Hybrid("KIT-WC07K3E5",(-5.,28.,1.),(5.,34.,6.),
            (0.,31.,3.),(1.,1.,1.),(0.,0.,0.),0.,START.isoformat(),
            (START+DAY).isoformat(),{"status":"RESEARCH_ACCEPTED","coverage":.8,
            "train_points":100,"common_test_points":30,"hybrid":{"mae_kw":.1}})
    def test_hybrid_inside_domain(self):
        r=conditional_cop(self.model(),origin=START+2*DAY,scenario_created_at=START+DAY,
                          ambient_c=2,supply_c=31,heat_kw=3)
        self.assertGreater(r["conditional_kwh"],0)
        self.assertFalse(r["defrost_included"])
    def test_hybrid_outside_domain(self):
        self.assertIsNone(conditional_cop(self.model(),origin=START+2*DAY,
            scenario_created_at=START+DAY,ambient_c=-7,supply_c=31,heat_kw=3))
    def test_unvalidated_at_issuance(self):
        self.assertIsNone(conditional_cop(self.model(),origin=START,
            scenario_created_at=START,ambient_c=2,supply_c=31,heat_kw=3))
    def test_future_scenario(self):
        self.assertIsNone(conditional_cop(self.model(),origin=START+2*DAY,
            scenario_created_at=START+3*DAY,ambient_c=2,supply_c=31,heat_kw=3))

if __name__=="__main__": unittest.main()

