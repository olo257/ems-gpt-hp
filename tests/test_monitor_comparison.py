from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo
from ems_gpt_hp.monitor_comparison import daily_balance, published_core, core_local_utc, measured_co
from ems_gpt_hp.operation_power import CHANNELS

UTC=timezone.utc
ZONE=ZoneInfo("Europe/Warsaw")

def live(t,e,h):
    return dict(slot_start_utc=t,sample_count=15,expected_samples=15,co_electric_kwh=e,co_thermal_kwh=h)

def store_with_rows(rows):
    return SimpleNamespace(operation_rows=lambda end:(rows,[],[]))

class DailyBalanceTest(TestCase):
    def test_midnight_and_partial_known_zero(self):
        at=datetime(2026,12,31,7,30,tzinfo=UTC)
        yesterday=datetime(2026,12,29,23,tzinfo=UTC)
        midnight=yesterday+timedelta(days=1)
        store=store_with_rows([live(yesterday,.1,.4),live(midnight,0,0),live(midnight+timedelta(minutes=15),.2,.6)])
        op=SimpleNamespace(archive=SimpleNamespace(read=lambda a,b,m:{
            (CHANNELS["dhw_electric_kwh"],midnight):.4,(CHANNELS["dhw_thermal_kwh"],midnight):1.2,
            (CHANNELS["cool_electric_kwh"],midnight):0,(CHANNELS["cool_thermal_kwh"],midnight):0}))
        result=daily_balance(store,op,at,ZONE)
        today=result["today"];prev=result["yesterday"]
        self.assertEqual(today["expected_slots"],33)
        self.assertFalse(today["closed"]);self.assertTrue(prev["closed"])
        self.assertEqual(prev["expected_slots"],96)
        self.assertAlmostEqual(today["modes"]["co"]["ee_kwh"],.2)
        self.assertEqual(today["modes"]["co"]["ee_slots"],2)
        self.assertAlmostEqual(prev["modes"]["co"]["ee_kwh"],.1)
        self.assertEqual(today["modes"]["dhw"]["ee_kwh"],.4)
        self.assertEqual(today["modes"]["cool"]["ee_kwh"],0)
        self.assertIsNone(today["modes"]["co"]["efficiency"])
        self.assertIsNone(prev["modes"]["dhw"]["ee_kwh"])
    def test_complete_elapsed_period_cop(self):
        midnight=datetime(2026,12,30,23,tzinfo=UTC)
        data=daily_balance(store_with_rows([live(midnight,.25,.75)]),None,midnight+timedelta(minutes=30),ZONE)
        self.assertEqual(data["today"]["expected_slots"],1)
        self.assertEqual(data["today"]["modes"]["co"]["efficiency"],3)
        self.assertIsNone(data["today"]["modes"]["cool"]["ee_kwh"])
    def test_dst_days(self):
        for day,hours in ((datetime(2026,3,30,8,tzinfo=UTC),23),(datetime(2026,10,26,8,tzinfo=UTC),25)):
            data=daily_balance(store_with_rows([]),None,day,ZONE)
            self.assertEqual(data["yesterday"]["expected_slots"],4*hours)
    def test_zero_and_incomplete_measurement(self):
        at=datetime(2026,12,31,7,30,tzinfo=UTC)
        rows=[live(at-timedelta(minutes=30),0,0),dict(live(at-timedelta(minutes=15),.1,.4),sample_count=14),live(at,.1,.4)]
        self.assertEqual(measured_co(store_with_rows(rows),at),[dict(slot_start_utc=at-timedelta(minutes=30),actual_kwh=0)])

class PublishedCoreTest(TestCase):
    def test_local_publication_and_dst(self):
        self.assertEqual(core_local_utc(datetime(2026,12,31,8,7),ZONE),datetime(2026,12,31,7,7,tzinfo=UTC))
        self.assertIsNone(core_local_utc(datetime(2026,10,25,2,7),ZONE))
        self.assertIsNone(core_local_utc(datetime(2026,3,29,2,7),ZONE))
    def mocked(self, rows, info):
        store=MagicMock()
        cur=store.connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect=[dict(run_id="r",published_at=datetime(2026,12,31,8,7),expected_slots=len(rows)),info]
        cur.fetchall.return_value=rows
        return store,cur
    def test_plan_provenance_no_fill(self):
        t=datetime(2026,12,31,7,tzinfo=UTC)
        source=[] 
        for i,v in enumerate([99,0,None,.25]):
            source.append(dict(slot_start_utc=t+timedelta(minutes=15*i),forecast_heat_pump_load_kwh=v))
        store,cur=self.mocked(source,dict(hp_mode="Heat+DHW",model="CONTINUOUS_CO_6H_24H_V1"))
        result=published_core(store,t+timedelta(minutes=10),ZONE)
        self.assertTrue(result["is_co"]);self.assertEqual(result["status"],"OK")
        self.assertEqual([x["core_kwh"] for x in result["steps"]],[0,None,.25])
        sql=cur.execute.call_args_list[0].args[0]
        self.assertIn("status='PUBLISHED'",sql);self.assertIn("validation_status='ACCEPTED'",sql)
    def test_cooling_and_ambiguous_grid(self):
        t=datetime(2026,12,31,7,15,tzinfo=UTC)
        row=dict(slot_start_utc=t,forecast_heat_pump_load_kwh=.1)
        store,_=self.mocked([row],dict(hp_mode="Cool+DHW",model=None))
        self.assertFalse(published_core(store,t,ZONE)["is_co"])
        store,_=self.mocked([row,row],{})
        self.assertEqual(published_core(store,t,ZONE)["status"],"INVALID_GRID")
