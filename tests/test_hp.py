from dataclasses import replace
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import ast
import csv
import json
import math
import unittest

from ems_gpt_hp import __version__
from ems_gpt_hp.physics import ThermalParameters, ThermalState, Weather, advance, emitted_heat, smooth
from ems_gpt_hp.data import ForecastInput, Observation, SLOT, utc_slot, read_history, read_forecast, validate_sequence
from ems_gpt_hp.calibration import fit, CalibrationError, Calibration
from ems_gpt_hp.forecast import forecast
from ems_gpt_hp.demo import synthetic, run_demo
from ems_gpt_hp.cli import main


class PhysicsTests(unittest.TestCase):
    def setUp(self):
        self.p = ThermalParameters()
        self.s = ThermalState(22, 32, 22)
        self.w = Weather(0, 10, 0)

    def test_water_first_law(self):
        for q in (0, 1, 3.5, 6, -1):
            with self.subTest(q=q):
                r = advance(self.p,self.s,self.w,q)
                self.assertAlmostEqual(r.heat_into_water_kwh,
                                       r.heat_to_room_kwh+r.water_storage_delta_kwh,places=10)

    def test_room_cools_when_off_and_water_equals_room(self):
        r = advance(self.p,ThermalState(22,22,22),self.w,0)
        self.assertLess(r.state.room_c,22)

    def test_water_keeps_emitting_after_stop(self):
        r=advance(self.p,self.s,self.w,0)
        self.assertGreater(r.heat_to_room_kwh,0)
        self.assertLess(r.state.water_c,32)

    def test_more_heat_raises_water_and_room(self):
        a,b=(advance(self.p,self.s,self.w,q) for q in (1,5))
        self.assertGreater(b.state.water_c,a.state.water_c)
        self.assertGreater(b.state.room_c,a.state.room_c)

    def test_sun_reduces_cooling(self):
        a=advance(self.p,self.s,self.w,0)
        b=advance(self.p,self.s,Weather(0,10,700),0)
        self.assertGreater(b.state.room_c,a.state.room_c)

    def test_mass_state_has_memory(self):
        r=advance(self.p,ThermalState(22,32,20),self.w,2)
        self.assertGreater(r.state.mass_c,20)
        self.assertLess(r.state.mass_c,22)

    def test_smoothing_bounds(self):
        self.assertEqual(smooth(2,3,0,12),2)
        self.assertGreater(smooth(2,3,1,12),2)
        self.assertLess(smooth(2,3,1,12),3)

    def test_no_emission_below_room(self):
        self.assertEqual(emitted_heat(self.p,19,21),0)

    def test_invalid_inputs(self):
        for f in (lambda: Weather(float("nan"),0,0), lambda: ThermalParameters(room_capacity_kwh_k=0),
                  lambda: ThermalState(21,32,True),lambda: advance(self.p,self.s,self.w,100),
                  lambda: advance(self.p,self.s,self.w,2,0)):
            with self.subTest(f=f),self.assertRaises(ValueError): f()


class DataTests(unittest.TestCase):
    def test_utc_conversion(self):
        self.assertEqual(utc_slot("2026-12-24T01:00:00+01:00").isoformat(),"2026-12-24T00:00:00+00:00")

    def test_dst_fold_distinct(self):
        self.assertNotEqual(utc_slot("2026-10-25T02:00:00+02:00"),utc_slot("2026-10-25T02:00:00+01:00"))

    def test_naive_and_misaligned_rejected(self):
        for s in ("2026-12-24T01:00:00","2026-12-24T01:07:00Z"):
            with self.assertRaises(ValueError): utc_slot(s)

    def test_mode_errors(self):
        t=utc_slot("2026-12-24T00:00Z")
        for mode,q in (("UNKNOWN",0),("HEAT",0),("DHW",1),("IDLE",1),("DEFROST",1)):
            with self.assertRaises(ValueError): ForecastInput(t,0,0,0,q,mode)

    def test_missing_is_not_zero_csv(self):
        with TemporaryDirectory() as d:
            f=Path(d)/"input.csv"
            f.write_text("start,room_c,water_c,outdoor_c,wind_kmh,irradiance_wm2,heat_into_water_kw,electric_kw,mode\n2026-12-24T00:00Z,22,30,0,5,0,,0,IDLE\n")
            rows=read_history(f)
            self.assertIsNone(rows[0].heat_into_water_kw)
            self.assertEqual(rows[0].electric_kw,0)

    def test_nonfinite_csv_rejected(self):
        with TemporaryDirectory() as d:
            f=Path(d)/"bad.csv"
            f.write_text("start,outdoor_c,wind_kmh,irradiance_wm2,heat_into_water_kw,mode\n2026-12-24T00:00Z,nan,0,0,0,IDLE\n")
            with self.assertRaises(ValueError):read_forecast(f)

    def test_duplicate_and_gap(self):
        t=utc_slot("2026-12-24T00:00Z")
        row=ForecastInput(t,0,0,0,0,"IDLE")
        with self.assertRaises(ValueError): validate_sequence([row,row])
        with self.assertRaises(ValueError): validate_sequence([row,replace(row,start=t+2*SLOT)],contiguous=True)

    def test_193_slots_rejected(self):
        t=utc_slot("2026-12-24T00:00Z")
        rows=[ForecastInput(t+i*SLOT,0,0,0,0,"IDLE") for i in range(193)]
        with self.assertRaises(ValueError):validate_sequence(rows,contiguous=True,max_slots=192)


class FitForecastTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.truth,cls.rows,cls.states,cls.inputs = synthetic(32)
        cls.i=len(cls.rows)-193
        cls.model=fit(cls.rows[:cls.i+1],data_origin="SYNTHETIC")

    def test_accepted_synthetic(self):
        self.assertTrue(self.model.validation["accepted"])
        self.assertLess(self.model.validation["room_rmse_c"],.1)
        self.assertGreaterEqual(self.model.validation["training_slots"],7*96)
        self.assertEqual(self.model.validation["longest_validation_h"],24)

    def test_parameter_recovery(self):
        for k in ("loss_kw_k","room_capacity_kwh_k","water_capacity_kwh_k","emitter_kw_k_n"):
            with self.subTest(k=k):
                self.assertAlmostEqual(getattr(self.model.thermal,k)/getattr(self.truth,k),1,delta=.03)

    def test_cop_validated(self):
        self.assertIsNotNone(self.model.cop)
        self.assertLess(self.model.validation["electric_mae_kw"],.05)

    def test_reject_short_history(self):
        with self.assertRaises(CalibrationError):fit(self.rows[:120])

    def test_reject_entirely_missing_heat(self):
        rows=[replace(r,heat_into_water_kw=None) for r in self.rows[:self.i+1]]
        with self.assertRaises(CalibrationError):fit(rows)

    def test_reject_unidentifiable_weather(self):
        rows=[replace(r,wind_kmh=0,irradiance_wm2=0) for r in self.rows[:self.i+1]]
        with self.assertRaises(CalibrationError):fit(rows)

    def test_reject_degraded_holdout(self):
        rows=list(self.rows[:self.i+1])
        cut=int(len(rows)*.8)
        rows[cut:]=[replace(r,room_c=r.room_c+2.5*math.sin(i/8)) for i,r in enumerate(rows[cut:])]
        with self.assertRaises(CalibrationError):fit(rows)

    def test_nonexistent_cop_remains_unknown(self):
        m=replace(self.model,cop=None)
        r=ForecastInput(self.inputs[self.i].start,1,4,0,2,"HEAT")
        res=forecast(m,self.states[self.i],[r],state_at=r.start)
        self.assertIsNone(res["electric_kwh"])
        self.assertEqual(res["known_electric_kwh"],0)
        self.assertEqual(res["electrical_missing_slots"],1)

    def test_cop_outside_domain_no_extrapolation(self):
        self.assertIsNone(self.model.cop.predict(-45,32,2))
        self.assertIsNone(self.model.cop.predict(0,84,2))

    def test_dhw_and_defrost_missing_not_zero(self):
        t=self.inputs[self.i].start
        rows=[ForecastInput(t,0,5,0,0,"DHW"),ForecastInput(t+SLOT,0,5,0,-1,"DEFROST")]
        res=forecast(self.model,self.states[self.i],rows,state_at=t)
        self.assertEqual(res["electrical_missing_slots"],2)
        self.assertIsNone(res["electric_kwh"])

    def test_dhw_explicit_electrical_energy(self):
        t=self.inputs[self.i].start
        r=ForecastInput(t,0,5,0,0,"DHW",2)
        res=forecast(self.model,self.states[self.i],[r],state_at=t)
        self.assertEqual(res["electric_kwh"],.5)
        self.assertFalse(res["actuation"])

    def test_measured_zero_override_preserved(self):
        t=self.inputs[self.i].start
        r=ForecastInput(t,0,5,0,0,"IDLE",0)
        res=forecast(self.model,self.states[self.i],[r],state_at=t)
        self.assertEqual(res["electric_kwh"],0)
        self.assertEqual(res["status"],"COMPLETE")

    def test_partial_total_never_masquerades_as_full(self):
        t=self.inputs[self.i].start
        rows=[ForecastInput(t,0,5,0,0,"IDLE",.1),ForecastInput(t+SLOT,0,5,0,0,"DHW")]
        res=forecast(self.model,self.states[self.i],rows,state_at=t)
        self.assertIsNone(res["electric_kwh"])
        self.assertAlmostEqual(res["known_electric_kwh"],.025)

    def test_48h_forecast(self):
        rows=self.inputs[self.i:self.i+192]
        r=forecast(self.model,self.states[self.i],rows,state_at=rows[0].start)
        self.assertEqual(r["horizon_h"],48)
        self.assertEqual(len(r["steps"]),192)
        self.assertEqual(r["forecast_kind"],"CONDITIONAL_THERMAL_SHADOW_ONLY")
        self.assertFalse(r["actuation"])
        rmse=math.sqrt(sum((s["room_end_c"]-t.room_c)**2 for s,t in zip(r["steps"],self.states[self.i+1:]))/192)
        self.assertLess(rmse,.1)

    def test_comfort_violation_report_only(self):
        r=self.inputs[self.i]
        res=forecast(self.model,self.states[self.i],[r],state_at=r.start,comfort_min_c=34,comfort_max_c=35)
        self.assertTrue(res["steps"][0]["comfort_violation"])
        self.assertFalse(res["actuation"])

    def test_no_future_fit_leak(self):
        row=self.inputs[self.i-1]
        with self.assertRaisesRegex(ValueError,"future leakage"):
            forecast(self.model,self.states[self.i-1],[row],state_at=row.start)

    def test_wrong_state_timestamp_rejected(self):
        r=self.inputs[self.i]
        with self.assertRaises(ValueError):
            forecast(self.model,self.states[self.i],[r],state_at=r.start+SLOT)

    def test_json_roundtrip(self):
        model=Calibration.from_dict(json.loads(json.dumps(self.model.to_dict(),allow_nan=False)))
        self.assertEqual(model.thermal,self.model.thermal)
        self.assertEqual(model.data_origin,"SYNTHETIC")

    def test_unaccepted_model_rejected(self):
        raw=self.model.to_dict()
        raw["validation"]["accepted"]=False
        with self.assertRaises(ValueError):Calibration.from_dict(raw)

    def test_missing_cop_fit_does_not_invent(self):
        rows=[replace(r,electric_kw=None) for r in self.rows[:self.i+1]]
        m=fit(rows)
        self.assertIsNone(m.cop)
        self.assertIsNone(m.idle_kw)
        self.assertEqual(m.validation["cop_status"],"UNAVAILABLE")

    def test_quantized_noisy_telemetry(self):
        import random
        rng=random.Random(606)
        rows=[replace(r,room_c=round(r.room_c/.1)*.1,
                      water_c=round(r.water_c/.25)*.25,
                      electric_kw=max(0,r.electric_kw*(1+rng.gauss(0,.05))))
              for r in self.rows[:self.i+1]]
        m=fit(rows,data_origin="SYNTHETIC")
        self.assertLess(m.validation["room_rmse_c"],.5)
        self.assertLess(m.validation["electric_mae_kw"],.5)

    def test_csv_cli_end_to_end(self):
        from dataclasses import asdict
        with TemporaryDirectory() as d:
            base=Path(d)
            hist=base/"history.csv"; inputs=base/"forecast.csv"; model=base/"model.json"
            start=base/"state.json"; output=base/"output.json"
            def write_csv(file, rows):
                with file.open("w",newline="") as stream:
                    vals=[asdict(r) for r in rows]
                    writer=csv.DictWriter(stream,fieldnames=vals[0].keys());writer.writeheader()
                    writer.writerows(vals)
            write_csv(hist,self.rows[:self.i+1])
            write_csv(inputs,self.inputs[self.i:self.i+192])
            start.write_text(json.dumps({**asdict(self.states[self.i]),"start_utc":self.inputs[self.i].start.isoformat()}))
            self.assertEqual(main(["fit","--history",str(hist),"--output",str(model)]),0)
            self.assertEqual(main(["forecast","--model",str(model),"--state",str(start),"--inputs",str(inputs),"--output",str(output)]),0)
            res=json.loads(output.read_text())
            self.assertEqual(len(res["steps"]),192)
            self.assertEqual(res["data_origin"],"USER_CSV_UNVERIFIED")
            self.assertFalse(res["actuation"])

    def test_no_actuator_or_network_imports(self):
        package=Path(__file__).resolve().parents[1]/"ems_gpt_hp"
        for f in package.glob("*.py"):
            imports=set()
            for node in ast.walk(ast.parse(f.read_text())):
                if isinstance(node,ast.Import):
                    imports.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node,ast.ImportFrom) and node.level==0:
                    imports.add((node.module or "").split(".")[0])
            denied={"requests","httpx","aiohttp","mqtt","paho","homeassistant","socket","subprocess"}
            if f.name not in {"learning_data.py","learning_app.py","recorder_recovery.py","weather_shadow.py","thermal_radiation.py"}:denied.add("urllib")
            if f.name not in {"learning_store.py","model_shadow.py","thermal_worker.py","garage_worker.py"}:denied.add("pymysql")
            self.assertFalse(imports & denied, f.name)

    def test_cli_writes_demo_and_version(self):
        self.assertEqual(__version__,"0.5.58")
        with TemporaryDirectory() as d:
            path=Path(d)/"result.json"
            self.assertEqual(main(["demo","--output",str(path)]),0)
            report=json.loads(path.read_text())
            self.assertEqual(report["model"]["data_origin"],"SYNTHETIC")
            self.assertFalse(report["forecast"]["actuation"])

    def test_cli_failure_preserves_previous_file(self):
        with TemporaryDirectory() as d:
            path=Path(d)/"previous.json";path.write_text("old")
            rc=main(["fit","--history",str(Path(d)/"missing.csv"),"--output",str(path)])
            self.assertEqual(rc,2)
            self.assertEqual(path.read_text(),"old")


if __name__=="__main__":
    unittest.main()

