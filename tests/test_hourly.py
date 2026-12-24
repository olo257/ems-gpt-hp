from datetime import datetime, timezone
from dataclasses import replace
from math import sin, cos, pi
from pathlib import Path
import csv
import tempfile
import unittest
from ems_gpt_hp.hourly import Hour, HOUR, index, issue, backtest, read_hourly, _cop_research
from ems_gpt_hp.cli import main

def synthetic_hourly(days=32):
    """Independent deterministic synthetic test data; not a measured home."""
    start = datetime(2026, 11, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(days*24):
        outdoor = 2+5*sin(i/34)+2*cos(i/24*2*pi)
        room_loss = 3.8-.16*outdoor+.15*sin(i/9)
        inlet = 29+.2*(3-outdoor)+.7*cos(i/19)
        outlet = inlet+2.5+.2*cos(i/11)
        cop = 4.1+.08*outdoor-.03*(outlet-32)-.05*room_loss
        electric = room_loss/cop
        dhw = 1.0 if i%24==6 else 0
        if dhw:
            electric *= .3
            room_loss *= .3
        rows.append(Hour(start+i*HOUR,electric,outdoor,room_loss,inlet,outlet,dhw,0))
    return rows

class HourlyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = synthetic_hourly()
        cls.origin=cls.rows[17*24].start

    def test_strict_timestamp(self):
        for t in ("2026-01-01T00:00:00", "2026-01-01T00:15:00Z"):
            with self.assertRaises(ValueError): Hour(t, .5, 1)

    def test_utc_conversion(self):
        self.assertEqual(Hour("2026-12-01T03:00:00+01:00",0,1).start.hour,2)

    def test_missing_and_zero_distinct(self):
        self.assertIsNone(Hour(self.origin,None,1).electric_kw)
        self.assertEqual(Hour(self.origin,0,1).electric_kw,0)

    def test_negative_invalid(self):
        with self.assertRaises(ValueError): Hour(self.origin,-1,1)

    def test_duplicate_invalid(self):
        with self.assertRaises(ValueError): index([self.rows[0]]*2)

    def test_out_of_order_invalid(self):
        with self.assertRaises(ValueError): index(self.rows[:2][::-1])

    def test_invalid_finite(self):
        with self.assertRaises(ValueError): Hour(self.origin,float("nan"),1)

    def test_issue_shape(self):
        result=issue(self.rows,self.origin)
        self.assertEqual(len(result["steps"]),48)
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
        rows=[replace(r,outdoor_c=None) if r.start==self.origin-HOUR else r for r in self.rows]
        result=issue(rows,self.origin)
        self.assertTrue(all(s["candidate_kwh"] is None for s in result["steps"]))
        self.assertTrue(all(s["core_hourly_proxy_kwh"] is not None for s in result["steps"]))

    def test_missing_recent_power(self):
        rows=[r for r in self.rows if r.start!=self.origin-HOUR]
        self.assertTrue(all(s["candidate_kwh"] is None for s in issue(rows,self.origin)["steps"]))

    def test_insufficient_training(self):
        result=issue(self.rows,self.rows[7*24].start)
        self.assertTrue(all(s["candidate_kwh"] is None for s in result["steps"]))

    def test_backtest_nonoverlap_equal_masks(self):
        report=backtest(self.rows)
        folds=report["folds"]
        self.assertGreater(len(folds),3)
        starts=[datetime.fromisoformat(x["issued_at_utc"]) for x in folds]
        self.assertTrue(all(b-a==48*HOUR for a,b in zip(starts,starts[1:])))
        n=report["metrics"]["candidate_48h"]["n"]
        self.assertEqual(n,report["requested_hours"])
        for name in ("core_proxy","persistence","same_hour"):
            self.assertEqual(n,report["metrics"][name+"_48h"]["n"])
        self.assertEqual(report["metrics"]["candidate_24h"]["n"],n//2)
        self.assertEqual(report["physical_calibration"],"NOT_EVALUATED_HOURLY_DATA")

    def test_backtest_missing_target_not_zero(self):
        rows=self.rows.copy()
        r=rows[15*24]
        rows[15*24]=replace(r,electric_kw=None)
        report=backtest(rows)
        self.assertLess(report["metrics"]["candidate_48h"]["n"],report["requested_hours"])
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
        self.assertEqual(report["train_hours"],0)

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
                writer=csv.DictWriter(stream,fieldnames=Hour.__dataclass_fields__)
                writer.writeheader()
                for r in self.rows:
                    writer.writerow(vars(r))
            self.assertEqual(read_hourly(src),self.rows)
            self.assertEqual(main(["hourly-issue","--history",str(src),"--origin",self.origin.isoformat(),"--output",str(dst)]),0)
            self.assertTrue(dst.is_file())

    def test_csv_invalid_preserves_output(self):
        with tempfile.TemporaryDirectory() as d:
            src=Path(d)/"bad.csv";dst=Path(d)/"result.json"
            src.write_text("start,electric_kw,outdoor_c\n2026-12-01T00:00:00Z,-2,1\n")
            dst.write_text("previous")
            self.assertEqual(main(["hourly-backtest","--history",str(src),"--output",str(dst)]),2)
            self.assertEqual(dst.read_text(),"previous")

if __name__=="__main__":
    unittest.main()
