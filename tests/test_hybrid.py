from datetime import datetime, timezone
from dataclasses import replace
from math import sin, cos, exp
from pathlib import Path
import tempfile
import json
import unittest

from ems_gpt_hp.catalog import PANASONIC_K7 as CAT, profile, Catalog, Performance
from ems_gpt_hp.data import SLOT
from ems_gpt_hp.telemetry import (Quarter, UNITS, EVENT_KEYS, FIVE_MS, QUARTER_MS,
    prepare, defrost_events, write_quarters, read_quarters, quality)
from ems_gpt_hp.hybrid import calibrate, Hybrid, scenario
from ems_gpt_hp.house_pilot import pilot
from ems_gpt_hp.cli import main

START=datetime(2026,12,1,tzinfo=timezone.utc)
MS=int(START.timestamp()*1000)

def synthetic_quarters(days=7):
    """Deterministic independent synthetic conditional test; not HASS data."""
    rows=[]
    for i in range(days*96):
        a=2+3*sin(i*.13);w=31.5+1.5*cos(i*.11);q=3.5+.7*sin(i*.073)
        ref=CAT.reference(a,w)[0]
        cop=ref*exp(.17+.02*(a-2)-.026*(w-31.5)-.08*(q-3.5))
        rows.append(Quarter(START+i*SLOT,a,w-4,w,14,30+4*cos(i*.13),q,q/cop,0,0,
                                    22+.15*sin(i*.015),78,a,max(0,2000*sin(i*.07)),
                                    8+2*sin(i*.31),q,"HEAT"))
    return rows

def fixture(n=3):
    vals={"outdoor":2,"inlet":28,"outlet":32,"flow":15,"freq":32,
          "heat":4,"electric":.8,"dhw":0,"cool":0,"room":22,"rh":80,
          "garden":2,"pv":0,"wind":10}
    raw={k:{"unit":unit,"rows":[[MS+i*FIVE_MS,MS+(i+1)*FIVE_MS,vals[k]] for i in range(n)]}
         for k,unit in UNITS.items()}
    events={k:[[MS-1000,state]] for k,state in zip(EVENT_KEYS,("off","Room","Heating","off","off","off"))}
    return raw,events

class CatalogTests(unittest.TestCase):
    def test_exact_identity(self):
        p=profile()
        self.assertEqual(p["indoor"],"WH-SDC0309K3E5")
        self.assertEqual(p["outdoor"],"WH-UDZ07KE5")
        self.assertEqual(p["backup_heater_kw"],3)
        self.assertFalse(p["actuation"])

    def test_all_six_points(self):
        for a,w,q,c in [(-7,35,5.75,2.95),(-7,55,5.35,1.98),(2,35,6.85,3.43),
                        (2,55,6.25,2.23),(7,35,7,4.86),(7,55,7,2.92)]:
            p=CAT.nominal(a,w)
            self.assertAlmostEqual(p.heat_kw,q);self.assertAlmostEqual(p.cop,c)
            self.assertAlmostEqual(p.electric_kw,q/c)

    def test_midpoint_interpolates_power(self):
        p=CAT.nominal(4.5,35)
        self.assertAlmostEqual(p.heat_kw,(6.85+7)/2)
        self.assertAlmostEqual(p.electric_kw,(6.85/3.43+7/4.86)/2)

    def test_no_catalog_extrapolation(self):
        for a,w in [(-8,35),(8,35),(2,34.9),(2,55.1)]:
            self.assertIsNone(CAT.nominal(a,w))

    def test_physics_prior_label(self):
        c,q,source=CAT.reference(2,30)
        self.assertGreater(c,CAT.nominal(2,35).cop)
        self.assertIsNone(q)
        self.assertEqual(source,"LOW_LIFT_PHYSICS_PRIOR_NOT_OEM")

    def test_no_extended_ambient_or_extreme_water(self):
        for a,w in [(-8,30),(8,30),(2,24.9),(2,56)]:
            self.assertIsNone(CAT.reference(a,w))

    def test_exact_profile_no_guess(self):
        with self.assertRaises(ValueError): profile("KIT-WC09K3E5")

    def test_generic_catalog_shape(self):
        with self.assertRaises(ValueError):
            Catalog("X","I","O",(2,1),(35,55),((Performance(3,3),),),"src",3)

class TelemetryTests(unittest.TestCase):
    def make(self,raw,events):
        return prepare(raw,events,START,START+SLOT)[0]

    def test_heat_and_signed_proxy(self):
        q=self.make(*fixture())
        self.assertEqual(q.mode,"HEAT")
        self.assertAlmostEqual(q.signed_water_proxy_kw,.06977*15*4)
        self.assertEqual(q.dhw,0)

    def test_missing_numeric_not_zero(self):
        raw,events=fixture()
        raw["electric"]["rows"].pop()
        q=self.make(raw,events)
        self.assertIsNone(q.electric);self.assertEqual(q.mode,"UNKNOWN")

    def test_missing_initial_event_no_backward_fill(self):
        raw,events=fixture()
        events["defrosting_state"]=[[MS+1000,"off"]]
        self.assertEqual(self.make(raw,events).mode,"UNKNOWN")

    def test_defrost_any_overlap(self):
        raw,events=fixture()
        events["defrosting_state"] += [[MS+1000,"on"],[MS+2000,"off"]]
        self.assertEqual(self.make(raw,events).mode,"DEFROST")
        r=defrost_events(events,START,START+SLOT)
        self.assertEqual(r["complete_on_off_episodes"],1)
        self.assertAlmostEqual(r["recorded_state_minutes"]["ON"],1/60)

    def test_aux_even_partial(self):
        raw,events=fixture()
        events["internal_heater_state"] += [[MS+1000,"on"],[MS+2000,"off"]]
        self.assertEqual(self.make(raw,events).mode,"AUX")

    def test_valve_transition(self):
        raw,events=fixture()
        events["threeway_valve_state"] += [[MS+1000,"Tank"]]
        q=self.make(raw,events)
        self.assertEqual(q.mode,"MIXED");self.assertIsNone(q.signed_water_proxy_kw)

    def test_tank_not_house(self):
        raw,events=fixture();events["threeway_valve_state"]=[[MS-1,"Tank"]]
        q=self.make(raw,events)
        self.assertEqual(q.mode,"DHW");self.assertIsNone(q.signed_water_proxy_kw)

    def test_unknown_heater_not_off(self):
        raw,events=fixture()
        events["external_heater_state"] += [[MS+1000,"unknown"]]
        self.assertEqual(self.make(raw,events).mode,"UNKNOWN")

    def test_duplicate_numeric(self):
        raw,events=fixture();raw["heat"]["rows"].append(raw["heat"]["rows"][0])
        with self.assertRaises(ValueError): self.make(raw,events)

    def test_invalid_units(self):
        raw,events=fixture();raw["heat"]["unit"]="W"
        with self.assertRaises(ValueError): self.make(raw,events)

    def test_bad_numeric_not_smoothed_away(self):
        raw,events=fixture();raw["inlet"]["rows"][0][2]=-128
        with self.assertRaises(ValueError): self.make(raw,events)

    def test_unavailable_defrost_duration(self):
        r=defrost_events({},START,START+SLOT)
        self.assertEqual(r["recorded_state_minutes"]["UNKNOWN"],15)

    def test_defrost_missing_never_zero_total(self):
        q=replace(self.make(*fixture()),mode="DEFROST",signed_water_proxy_kw=None)
        r=quality([q])
        self.assertIsNone(r["defrost_negative_net_proxy_kwh"])
        self.assertIsNone(r["defrost_energy_loss_kwh"])
        self.assertEqual(r["defrost_missing_signed_proxy_quarters"],1)

    def test_csv_roundtrip_and_quality(self):
        q=self.make(*fixture())
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)/"q.csv";write_quarters(out,[q])
            self.assertEqual(read_quarters(out),[q])
        self.assertEqual(quality([q])["mode_counts"],{"HEAT":1})

class HybridTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=synthetic_quarters()
        cls.report=calibrate(cls.rows)
        cls.model=Hybrid.from_dict(cls.report["model_parameters"])
        cls.t=cls.rows[-1].start+SLOT

    def test_research_gate(self):
        r=self.report
        self.assertEqual(r["status"],"RESEARCH_ACCEPTED")
        self.assertFalse(r["actuation"])
        self.assertGreaterEqual(r["coverage"],.6)
        self.assertLess(r["hybrid"]["mae_kw"],r["reference"]["mae_kw"])

    def test_predict_valid(self):
        p=self.model.predict(2,31.5,3.5)
        self.assertGreater(p["cop"],0);self.assertAlmostEqual(p["electric_kw"],3.5/p["cop"])
        self.assertIsNone(p["nominal_heat_kw"])
        self.assertFalse(p["actuation"])

    def test_outside_training_domain(self):
        for a,w,q in [(10,31.5,3.5),(2,25,3.5),(2,31.5,7)]:
            self.assertIsNone(self.model.predict(a,w,q))

    def test_reject_insufficient_or_defrost(self):
        self.assertEqual(calibrate(self.rows[:100])["status"],"UNAVAILABLE")
        self.assertIsNone(calibrate([replace(r,mode="DEFROST") for r in self.rows])["model_parameters"])

    def test_holdout_outside_domain(self):
        cut=int(.8*len(self.rows))
        rows=self.rows[:cut]+[replace(r,outdoor=-6.5) for r in self.rows[cut:]]
        r=calibrate(rows);self.assertEqual(r["status"],"REJECTED")
        self.assertIsNone(r["model_parameters"])

    def test_training_no_future_leak(self):
        cut=int(.8*len(self.rows))
        rows=self.rows[:cut]+[replace(r,electric=r.electric*1.03) for r in self.rows[cut:]]
        alt=calibrate(rows)
        self.assertEqual(alt["model_parameters"]["coefficients"],self.report["model_parameters"]["coefficients"])
        self.assertEqual(alt["model_parameters"]["trained_until_utc"],self.report["model_parameters"]["trained_until_utc"])

    def test_reject_invalid_calibration(self):
        obj=dict(self.report["model_parameters"]);obj["validation"]={"status":"REJECTED"}
        with self.assertRaises(ValueError): Hybrid.from_dict(obj)

    def test_unknown_defrost_not_zero(self):
        rows=[{"start":self.t,"mode":"HEAT","ambient_c":2,"supply_c":31.5,"heat_kw":3.5},
              {"start":self.t+SLOT,"mode":"DEFROST","heat_kw":-1}]
        p=scenario(self.model,rows)
        self.assertEqual(p["electrical_missing_slots"],1)
        self.assertIsNone(p["electric_kwh"]);self.assertGreater(p["known_electric_kwh"],0)

    def test_defrost_explicit(self):
        p=scenario(self.model,[{"start":self.t,"mode":"DEFROST","heat_kw":-1,"electric_override_kw":.5}])
        self.assertEqual(p["electric_kwh"],.125)
        self.assertEqual(p["steps"][0]["source"],"EXPLICIT_INPUT")

    def test_no_future_validation_leak(self):
        with self.assertRaises(ValueError):
            scenario(self.model,[{"start":self.t-SLOT,"mode":"HEAT","heat_kw":3}])

    def test_no_gaps(self):
        rows=[{"start":self.t+i*SLOT,"mode":"IDLE","heat_kw":0} for i in (0,2)]
        with self.assertRaises(ValueError): scenario(self.model,rows)

    def test_heat_zero_override(self):
        with self.assertRaises(ValueError):
            scenario(self.model,[{"start":self.t,"mode":"HEAT","heat_kw":3,"electric_override_kw":0}])

    def test_house_pilot_never_accepted(self):
        r=pilot(self.rows)
        self.assertFalse(r["physical_calibration_accepted"])
        self.assertFalse(r["actuation"])

    def test_modulation_diagnostic_is_descriptive(self):
        r=self.report["modulation_diagnostic"]
        self.assertTrue(r["causal_effect_not_established"])
        self.assertTrue(r["future_frequency_not_assumed"])
        self.assertEqual(sum(b["n"] for b in r["bins"]),r["n"])

    def test_cli_fit_and_scenario_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            src=Path(d)/"q.csv";model=Path(d)/"model.json"
            inputs=Path(d)/"scenario.csv";out=Path(d)/"scenario.json"
            write_quarters(src,self.rows)
            self.assertEqual(main(["hybrid-fit","--history",str(src),"--output",str(model)]),0)
            inputs.write_text("start,mode,ambient_c,supply_c,heat_kw\n"+self.t.isoformat()+",HEAT,2,31.5,3.5\n")
            self.assertEqual(main(["hybrid-scenario","--model",str(model),"--inputs",str(inputs),"--output",str(out)]),0)
            self.assertGreater(json.loads(out.read_text())["electric_kwh"],0)
    def test_cli_catalog(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"catalog.json"
            self.assertEqual(main(["catalog","--output",str(p)]),0)
            self.assertEqual(json.loads(p.read_text())["model"],CAT.model)

if __name__=="__main__":
    unittest.main()
