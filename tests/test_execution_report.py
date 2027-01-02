from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock, MagicMock
from zoneinfo import ZoneInfo
from ems_gpt_hp.research_reporting import execution_report
from ems_gpt_hp.monitor_comparison import daily_balance, canonical_actuals, canonical_hourly
from ems_gpt_hp.operation_power import CHANNELS
from ems_gpt_hp.learning_store import Store

UTC=timezone.utc
H=timedelta(hours=1)
Q=timedelta(minutes=15)
ZONE=ZoneInfo("Europe/Warsaw")

class ExecutionTests(TestCase):
    def setUp(self):
        self.end=datetime(2026,12,30,13,15,tzinfo=UTC)
        self.start=self.end-168*H
        self.slots=[self.start+i*Q for i in range(672)]
        self.co=[dict(slot_start_utc=t,sample_count=15,expected_samples=15,co_electric_kwh=.25,co_thermal_kwh=.75,defrost_sample_minutes=2) for t in self.slots]
        self.op={(eid,t):v for t in self.slots for eid,v in zip(CHANNELS.values(),(.5,1.5,0,0))}
        self.fc=[dict(slot_start_utc=t,candidate_kwh=.25) for t in self.slots]
        self.store=Mock()
        self.store.operation_rows.side_effect=lambda *a,**k:(self.co,[],[])
        self.store.execution_forecast_slots.side_effect=lambda *a:self.fc
        self.power=Mock()
        self.power.archive.read.side_effect=lambda *a:self.op

    def report(self):
        return execution_report(self.store,self.power,self.end+Q,ZONE)["modes"]

    def test_common_window_and_ratios(self):
        modes=self.report()
        for mode,days in modes.items():
            self.assertEqual(sum(d["expected_slots"] for d in days),672)
            self.assertEqual(len(days),8)
            self.assertTrue(days[0]["partial"] and days[-1]["partial"])
        co,dhw,cool=[modes[k][1] for k in ("co","dhw","cool")]
        self.assertEqual((co["actual_ee"],co["actual_thermal"],co["actual_efficiency"],co["forecast_ee"],co["defrost_minutes"]),(24,72,3,24,192))
        self.assertEqual((dhw["actual_ee"],dhw["actual_efficiency"]),(48,3))
        self.assertEqual((cool["actual_ee"],cool["actual_thermal"],cool["actual_ee_slots"],cool["actual_efficiency"]),(0,0,96,None))
        self.assertIsNone(dhw["forecast_ee"])
        self.assertIsNone(co["forecast_thermal"])

    def test_gaps_and_invalid_readings(self):
        self.co[-1]["co_thermal_kwh"]=None
        self.co[-1]["defrost_sample_minutes"]=16
        self.fc[-1]["candidate_kwh"]=None
        del self.op[CHANNELS["cool_electric_kwh"],self.slots[-1]]
        del self.op[CHANNELS["dhw_thermal_kwh"],self.slots[-1]]
        modes=self.report()
        co,dhw,cool=[modes[k][0] for k in ("co","dhw","cool")]
        n=co["expected_slots"]
        self.assertEqual(co["forecast_ee_slots"],n-1)
        self.assertEqual(co["forecast_ee"],(n-1)/4)
        self.assertIsNone(co["actual_efficiency"])
        self.assertEqual(co["defrost_slots"],n-1)
        self.assertIsNone(dhw["actual_efficiency"])
        self.assertEqual(cool["actual_ee_slots"],n-1)
        self.assertEqual(cool["actual_ee"],0)

    def test_archived_energy_profile_fills_only_supported_channels(self):
        shadow=Mock()
        shadow.execution_energy_forecasts.return_value={self.slots[-1]:{
            "co_thermal_kwh":.8,"dhw_electric_kwh":0,"dhw_thermal_kwh":0}}
        report=execution_report(self.store,self.power,self.end+Q,ZONE,shadow_store=shadow,shadow_site="test")
        co,dhw,cool=[report["modes"][key][0] for key in ("co","dhw","cool")]
        self.assertEqual((co["forecast_thermal"],co["forecast_thermal_slots"]),(.8,1))
        self.assertEqual((dhw["forecast_ee"],dhw["forecast_thermal"],dhw["forecast_ee_slots"]),(0,0,1))
        self.assertIsNone(cool["forecast_ee"])
        self.assertEqual(report["sources"]["energy_forecast"],"OK")
        shadow.execution_energy_forecasts.assert_called_once_with("test",self.start,self.end)

    def test_signed_co_thermal_during_defrost(self):
        self.co[-1]["co_thermal_kwh"]=-.5
        co=self.report()["co"][0]
        self.assertEqual(co["actual_thermal_slots"],co["expected_slots"])
        self.assertEqual(co["actual_thermal"],.75*(co["expected_slots"]-1)-.5)

    def test_no_data_not_zero(self):
        self.co=[];self.op={};self.fc=[]
        for days in self.report().values():
            for d in days:
                self.assertIsNone(d["actual_ee"])
                self.assertEqual(d["actual_ee_slots"],0)
                self.assertIsNone(d["forecast_ee"])

    def test_dst_fall_and_spring(self):
        for end,day,n in [(datetime(2026,10,26,12,tzinfo=UTC),"2026-10-25",100),
                          (datetime(2026,3,30,12,tzinfo=UTC),"2026-03-29",92)]:
            self.end=end;self.co=[];self.op={};self.fc=[]
            days=self.report()["co"]
            target=next(d for d in days if d["local_day"]==day)
            self.assertEqual(target["expected_slots"],n)
            self.assertFalse(target["partial"])
            self.assertEqual(sum(d["expected_slots"] for d in days),672)

    def test_source_failure_is_independent(self):
        self.store.execution_forecast_slots.side_effect=RuntimeError()
        report=execution_report(self.store,None,self.end+Q,ZONE)
        self.assertEqual(report["sources"],{"co":"OK","forecast":"UNAVAILABLE","operation":"UNAVAILABLE"})
        self.assertEqual(report["end_utc"],self.end)
        self.assertEqual(report["modes"]["co"][1]["actual_ee"],24)
        self.assertIsNone(report["modes"]["dhw"][1]["actual_ee"])

    def test_shared_actuals_exactly_equal_both_reports_and_chart(self):
        actuals=canonical_actuals(self.store,self.power,self.start,self.end)
        balance=daily_balance(self.store,self.power,self.end+Q,ZONE,actuals=actuals)
        execution=execution_report(self.store,self.power,self.end+Q,ZONE,actuals=actuals)
        for period in ("today","yesterday"):
            day=balance[period]
            for mode,v in day["modes"].items():
                row=next(r for r in execution["modes"][mode] if r["local_day"]==day["local_day"])
                self.assertEqual(v["ee_kwh"],row["actual_ee"])
                self.assertEqual(v["thermal_kwh"],row["actual_thermal"])
                self.assertEqual(v["efficiency"],row["actual_efficiency"])
                self.assertEqual(v["ee_slots"],row["actual_ee_slots"])
        self.store.operation_rows.assert_called_once()
        self.power.archive.read.assert_called_once()
        chart=canonical_hourly(*actuals[:2],self.end-H-Q,self.end-Q)
        self.assertEqual(chart[0]["co_electric_kwh"],1)
        self.assertEqual(chart[0]["dhw_electric_kwh"],2)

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
