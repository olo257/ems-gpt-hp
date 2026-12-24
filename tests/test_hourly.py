from datetime import datetime, timezone, timedelta
from dataclasses import replace
from math import sin, cos, pi
from pathlib import Path
import csv
import tempfile
import unittest
from ems_gpt_hp.hourly import Quarter, SLOT, HORIZON_SLOTS, index, issue, backtest, read_quarters, _core_proxy, _cop_research
from ems_gpt_hp.cli import main

def synthetic_quarters(days=32):
    """Independent deterministic synthetic test data; not a measured home."""
    start = datetime(2026, 11, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(days*24*4):
        hour = i/4
        quarter_of_day = i%(24*4)
        outdoor = 2+5*sin(hour/34)+2*cos(hour/24*2*pi)
        room_loss = 3.8-.16*outdoor+.15*sin(hour/9)
        inlet = 29+.2*(3-outdoor)+.7*cos(hour/19)
        outlet = inlet+2.5+.2*cos(hour/11)
        cop = 4.1+.08*outdoor-.03*(outlet-32)-.05*room_loss
        electric = room_loss/cop
        dhw = 1.0 if 24 <= quarter_of_day < 28 else 0
        if dhw:
            electric *= .3
            room_loss *= .3
        rows.append(Quarter(start+i*SLOT,electric,outdoor,room_loss,inlet,outlet,dhw,0))
    return rows

class HourlyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = synthetic_quarters()
        cls.origin=cls.rows[17*24*4].start

    def test_strict_timestamp(self):
        for t in ("2026-01-01T00:00:00", "2026-01-01T00:07:00Z"):
            with self.assertRaises(ValueError): Quarter(t, .5, 1)

    def test_utc_conversion(self):
        self.assertEqual(Quarter("2026-12-01T03:15:00+01:00",0,1).start.hour,2)

    def test_missing_and_zero_distinct(self):
        self.assertIsNone(Quarter(self.origin,None,1).electric_kw)
        self.assertEqual(Quarter(self.origin,0,1).electric_kw,0)

    def test_negative_invalid(self):
        with self.assertRaises(ValueError): Quarter(self.origin,-1,1)

    def test_duplicate_invalid(self):
        with self.assertRaises(ValueError): index([self.rows[0]]*2)

    def test_out_of_order_invalid(self):
        with self.assertRaises(ValueError): index(self.rows[:2][::-1])

    def test_invalid_finite(self):
        with self.assertRaises(ValueError): Quarter(self.origin,float("nan"),1)

    def test_issue_shape(self):
        result=issue(self.rows,self.origin)
        self.assertEqual(len(result["steps"]),HORIZON_SLOTS)
        self.assertEqual(result["resolution_minutes"],15)
        self.assertFalse(result["actuation"])
        self.assertTrue(result["research_only"])
        self.assertGreater(result["training_examples"],144)
        self.assertTrue(all(s["candidate_kwh"] is not None and s["candidate_kwh"]>=0 for s in result["steps"]))

    def test_no_future_leakage(self):
        old=issue(self.rows,self.origin)
        changed=[replace(r,electric_kw=20,outdoor_c=-40) if r.start>=self.origin else r for r in self.rows]
        self.assertEqual(old,issue(changed,self.origin))
        self.assertEqual(old,issue([r for r in self.rows if r.start<self.origin],self.origin))

    def test_missing_recent_temperature(self):
        rows=[replace(r,outdoor_c=None) if r.start==self.origin-SLOT else r for r in self.rows]
        result=issue(rows,self.origin)
        self.assertTrue(all(s["candidate_kwh"] is None for s in result["steps"]))
        self.assertTrue(all(s["core_proxy_kwh"] is not None for s in result["steps"]))

    def test_missing_recent_power(self):
        rows=[r for r in self.rows if r.start!=self.origin-SLOT]
        self.assertTrue(all(s["candidate_kwh"] is None for s in issue(rows,self.origin)["steps"]))

    def test_insufficient_training(self):
        result=issue(self.rows,self.rows[7*24*4].start)
        self.assertTrue(all(s["candidate_kwh"] is None for s in result["steps"]))

    def test_backtest_nonoverlap_equal_masks(self):
        report=backtest(self.rows)
        folds=report["folds"]
        self.assertGreater(len(folds),3)
        starts=[datetime.fromisoformat(x["issued_at_utc"]) for x in folds]
        self.assertTrue(all(b-a==timedelta(hours=48) for a,b in zip(starts,starts[1:])))
        n=report["metrics"]["candidate_48h"]["n"]
        self.assertEqual(n,report["requested_slots"])
        for name in ("core_proxy","persistence","same_hour"):
            self.assertEqual(n,report["metrics"][name+"_48h"]["n"])
        self.assertEqual(report["metrics"]["candidate_24h"]["n"],n//2)
        self.assertEqual(report["physical_calibration"],"NOT_EVALUATED_QUARTER_HOUR_DATA")

    def test_backtest_missing_target_not_zero(self):
        rows=self.rows.copy()
        r=rows[15*24*4]
        rows[15*24*4]=replace(r,electric_kw=None)
        report=backtest(rows)
        self.assertLess(report["metrics"]["candidate_48h"]["n"],report["requested_slots"])
        self.assertEqual(report["metrics"]["candidate_48h"]["n"],report["metrics"]["core_proxy_48h"]["n"])

    def test_cop_conditional_only(self):
        report=_cop_research(self.rows)
        self.assertEqual(report["status"],"EXPLORATORY_ONLY")
        self.assertTrue(report["conditional_measured_inputs"])
        self.assertTrue(report["defrost_not_verified"])
        self.assertLessEqual(report["coverage"],1)

    def test_cop_missing_dhw_disqualifies(self):
        report=_cop_research([replace(r,dhw_kw=None) for r in self.rows])
        self.assertEqual(report["status"],"UNAVAILABLE")
        self.assertEqual(report["train_slots"],0)

    def test_cop_outside_domain_no_extrapolation(self):
        cut=int(len(self.rows)*.8)
        altered=self.rows[:cut]+[replace(r,outdoor_c=-30) for r in self.rows[cut:]]
        report=_cop_research(altered)
        self.assertEqual(report["coverage"],0)
        self.assertIsNone(report["metrics"])

    def test_no_actuation_output(self):
        self.assertNotIn("commands",issue(self.rows,self.origin))
        self.assertFalse(backtest(self.rows)["actuation"])

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            src=Path(d)/"history.csv"
            dst=Path(d)/"forecast.json"
            with src.open("w",newline="") as stream:
                writer=csv.DictWriter(stream,fieldnames=Quarter.__dataclass_fields__)
                writer.writeheader()
                for r in self.rows:
                    writer.writerow(vars(r))
            self.assertEqual(read_quarters(src),self.rows)
            self.assertEqual(main(["quarter-hour-issue","--history",str(src),"--origin",self.origin.isoformat(),"--output",str(dst)]),0)
            self.assertTrue(dst.is_file())

    def test_csv_invalid_preserves_output(self):
        with tempfile.TemporaryDirectory() as d:
            src=Path(d)/"bad.csv";dst=Path(d)/"result.json"
            src.write_text("start,electric_kw,outdoor_c\n2026-12-01T00:00:00Z,-2,1\n")
            dst.write_text("previous")
            self.assertEqual(main(["quarter-hour-backtest","--history",str(src),"--output",str(dst)]),2)
            self.assertEqual(dst.read_text(),"previous")

    def test_quarter_threshold_matches_core_strict_boundary(self):
        rows = [Quarter(self.origin - timedelta(days=1, minutes=15*i),
                        value, 0) for i, value in enumerate([0.08, 0.084, 0.0])]
        data = {r.start:r for r in rows}
        # Only 0.084 kW × 0.25 h = 0.021 kWh is active.
        self.assertAlmostEqual(_core_proxy(data, self.origin, self.origin), 0.021)

    def test_core_proxy_uses_quarter_samples_and_7_14_28_weights(self):
        plan = datetime(2026, 12, 24, tzinfo=timezone.utc)
        rows = [
            Quarter(plan - timedelta(days=1), 0.4, 0),
            Quarter(plan - timedelta(days=8), 0.8, 0),
            Quarter(plan - timedelta(days=15), 1.2, 0),
        ]
        data = {r.start:r for r in rows}
        # Active-power means 0.4/0.8/1.2 kW, weighted to 0.55 kW;
        # a forecast slot contains 0.25 h, therefore 0.1375 kWh.
        self.assertAlmostEqual(_core_proxy(data, plan, plan), 0.1375)

    def test_cycle_stops_and_missing_zero_are_not_hourly_aggregated(self):
        plan = datetime(2026, 12, 24, tzinfo=timezone.utc)
        rows = []
        for age in range(1, 29):
            day_start = plan - timedelta(days=age)
            for slot in range(96):
                if age == 1 and slot == 0:
                    continue  # one missing active quarter is not turned into zero
                # Full-quarter on periods with a long stop every third hour.
                on = (slot // 4) % 3 < 2 and (slot // 4) % 24 < 12
                power = 2.4 if on else 0.0
                rows.append(Quarter(day_start + slot*SLOT, power, 0))
            # Missing history remains absent; it is not synthesized as zero.
        proxy = _core_proxy({r.start:r for r in rows}, plan, plan)
        self.assertAlmostEqual(proxy, 0.6)

    def test_24_7_projection_matches_15kwh_5kw_reference(self):
        plan = datetime(2026, 12, 24, tzinfo=timezone.utc)
        rows = [Quarter(plan - timedelta(days=age) + slot*SLOT, 0.6, 0)
                for age in range(1, 29) for slot in range(96)]
        slot_energy = _core_proxy({r.start:r for r in rows}, plan, plan)
        daily_energy = slot_energy * 4 * 24
        self.assertAlmostEqual(slot_energy, 0.15)
        self.assertAlmostEqual(daily_energy, 14.4)
        self.assertLessEqual(0.6, 5.0)
        self.assertAlmostEqual(daily_energy/15.0, 0.96)

    def test_issue_uses_192_quarter_slots(self):
        result = issue(self.rows, self.origin)
        times = [datetime.fromisoformat(x["start_utc"]) for x in result["steps"]]
        self.assertTrue(all(b-a == SLOT for a,b in zip(times,times[1:])))
        self.assertEqual(times[-1]-times[0], timedelta(hours=47, minutes=45))

if __name__=="__main__":
    unittest.main()
