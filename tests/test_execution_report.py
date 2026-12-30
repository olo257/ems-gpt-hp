from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock, MagicMock
from zoneinfo import ZoneInfo
from ems_gpt_hp.research_reporting import execution_days, execution_report
from ems_gpt_hp.learning_store import Store

UTC=timezone.utc
H=timedelta(hours=1)
Q=timedelta(minutes=15)
ZONE=ZoneInfo("Europe/Warsaw")


class ExecutionTests(TestCase):
    def setUp(self):
        self.end=datetime(2026,12,30,13,tzinfo=UTC)
        self.start=self.end-168*H
        self.hours=[self.start+i*H for i in range(168)]
        self.co=[dict(hour_start_utc=t,co_electric_kwh=1,co_thermal_kwh=3,defrost_sample_minutes=2) for t in self.hours]
        self.op=[dict(hour_start_utc=t,dhw_electric_kwh=2,dhw_thermal_kwh=6,cool_electric_kwh=0,cool_thermal_kwh=0) for t in self.hours]
        self.fc=[dict(slot_start_utc=t+i*Q,candidate_kwh=.25) for t in self.hours for i in range(4)]

    def report(self):
        return execution_days(self.co,self.op,self.fc,self.start,self.end,ZONE)["modes"]

    def test_common_window_and_ratios(self):
        modes=self.report()
        for mode,days in modes.items():
            self.assertEqual(sum(d["expected_hours"] for d in days),168)
            self.assertEqual(len(days),8)
            self.assertTrue(days[0]["partial"] and days[-1]["partial"])
        co,dhw,cool=[modes[k][1] for k in ("co","dhw","cool")]
        self.assertEqual((co["actual_ee"],co["actual_thermal"],co["actual_efficiency"],co["forecast_ee"],co["defrost_minutes"]),(24,72,3,24,48))
        self.assertEqual((dhw["actual_ee"],dhw["actual_efficiency"]),(48,3))
        self.assertEqual((cool["actual_ee"],cool["actual_thermal"],cool["actual_ee_hours"],cool["actual_efficiency"]),(0,0,24,None))
        for mode in modes:
            self.assertIsNone(modes[mode][1]["forecast_thermal"])
            self.assertIsNone(modes[mode][1]["forecast_efficiency"])
        self.assertIsNone(dhw["forecast_ee"])

    def test_gaps_and_invalid_readings(self):
        self.co[-1]["co_thermal_kwh"]=None
        self.co[-1]["defrost_sample_minutes"]=61
        self.fc[-1]["candidate_kwh"]=None
        self.op[-1]["cool_electric_kwh"]=float("nan")
        self.op[-1]["dhw_thermal_kwh"]=-1
        modes=self.report()
        co,dhw,cool=[modes[k][0] for k in ("co","dhw","cool")]
        n=co["expected_hours"]
        self.assertEqual(co["forecast_ee_hours"],n-1)
        self.assertEqual(co["forecast_ee"],n-1)
        self.assertIsNone(co["actual_efficiency"])
        self.assertEqual(co["defrost_hours"],n-1)
        self.assertIsNone(dhw["actual_efficiency"])
        self.assertEqual(cool["actual_ee_hours"],n-1)
        self.assertEqual(cool["actual_ee"],0)

    def test_signed_co_thermal_during_defrost(self):
        self.co[-1]["co_thermal_kwh"]=-2
        co=self.report()["co"][0]
        self.assertEqual(co["actual_thermal_hours"],co["expected_hours"])
        self.assertEqual(co["actual_thermal"],3*(co["expected_hours"]-1)-2)

    def test_no_data_not_zero(self):
        self.co=[];self.op=[];self.fc=[]
        for days in self.report().values():
            for d in days:
                self.assertIsNone(d["actual_ee"])
                self.assertEqual(d["actual_ee_hours"],0)
                self.assertIsNone(d["forecast_ee"])

    def test_dst_fall_and_spring(self):
        for end,day,n in [(datetime(2026,10,26,12,tzinfo=UTC),"2026-10-25",25),
                          (datetime(2026,3,30,12,tzinfo=UTC),"2026-03-29",23)]:
            days=execution_days([],[],[],end-168*H,end,ZONE)["modes"]["co"]
            target=next(d for d in days if d["local_day"]==day)
            self.assertEqual(target["expected_hours"],n)
            self.assertFalse(target["partial"])
            self.assertEqual(sum(d["expected_hours"] for d in days),168)

    def test_source_failure_is_independent(self):
        store=Mock();store.hourly.return_value=self.co
        store.execution_forecast_slots.side_effect=RuntimeError()
        report=execution_report(store,None,self.end+Q,ZONE)
        self.assertEqual(report["sources"],{"co":"OK","forecast":"UNAVAILABLE","operation":"UNAVAILABLE"})
        self.assertEqual(report["end_utc"],self.end)
        self.assertEqual(report["modes"]["co"][1]["actual_ee"],24)
        self.assertIsNone(report["modes"]["dhw"][1]["actual_ee"])

    def test_sql_is_bounded_and_read_only(self):
        store=MagicMock()
        conn=MagicMock()
        store.connection.return_value.__enter__.return_value=conn
        cur=conn.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=self.fc[:1]
        rows=Store.execution_forecast_slots(store,self.start,self.end)
        self.assertEqual(rows,self.fc[:1])
        sql,params=cur.execute.call_args.args
        self.assertTrue(sql.startswith("SELECT"))
        self.assertIn("b.issued_at_utc <s.slot_start_utc",sql)
        self.assertIn("ROW_NUMBER()",sql)
        self.assertIn("LIMIT 672",sql)
        self.assertEqual(params[0],self.start.replace(tzinfo=None))
