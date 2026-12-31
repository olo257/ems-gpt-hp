from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock
from zoneinfo import ZoneInfo
from ems_gpt_hp.dashboard import snapshot
from ems_gpt_hp.learning_app import Status, make_handler
from ems_gpt_hp.operation_power import CHANNELS
import json
from urllib.request import urlopen
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
import threading

AT=datetime(2026,12,31,16,27,tzinfo=timezone.utc)
Q=timedelta(minutes=15)
END=datetime(2026,12,31,16,0,tzinfo=timezone.utc)
ZONE=ZoneInfo("Europe/Warsaw")

class DashboardTests(TestCase):
    def setUp(self):
        self.store=Mock()
        self.status=Status()
        self.status.update(database="CONNECTED")
        self.store.overview.return_value={"room_coverage":{"available_quarters":12,"expected_quarters":96}}
        self.store.temperature_view.return_value={"contract":"CORE_TEMPERATURE_VIEW_V1","expected_quarters":96,
            "window_start_utc":"2026-12-30T16:15:00+00:00","window_end_utc":"2026-12-31T16:15:00+00:00",
            "channels":{"room":{"available":95,"missing":1},"outdoor":{"available":94,"missing":2}}}
        self.store.operation_rows.return_value=([dict(slot_start_utc=END-Q,sample_count=15,expected_samples=15,co_electric_kwh=.25,co_thermal_kwh=.75)],[],[])
        self.store.forecast_view.return_value={"batch":None,"steps":[]}
        self.store.execution_forecast_slots.return_value=[]
        self.store.hourly.return_value=[]
        self.power=Mock()
        self.power.archive.read.return_value={(CHANNELS["dhw_electric_kwh"],END-Q):.5}
        self.power.instant.return_value={"mode":"IDLE"}

    def get(self,hours=48):
        return snapshot(self.store,self.status,ZONE,AT,hours,self.power)

    def test_one_generation_equal_measurement_and_temperature_coverage(self):
        d=self.get()
        self.assertEqual(d["as_of_utc"],AT)
        self.assertEqual(d["energy_end_utc"],END)
        self.assertEqual(d["balance"]["today"]["modes"]["co"]["ee_kwh"],.25)
        self.assertEqual(d["execution"]["modes"]["co"][0]["actual_ee"],.25)
        self.assertEqual(d["comparison"]["actual"],[{"slot_start_utc":END-Q,"actual_kwh":.25}])
        self.assertEqual(d["status"]["data"]["room_coverage"]["available_quarters"],95)
        self.assertEqual(d["status"]["data"]["room_coverage"]["shared_outdoor_quarters"],94)
        self.assertEqual(d["status"]["data"]["room_coverage"]["end_utc"],d["temperatures"]["window_end_utc"])
        self.store.operation_rows.assert_called_once()
        self.power.archive.read.assert_called_once()
        self.store.latest_forecast_batch.assert_not_called()
        self.store.forecast_view.assert_called_once()
        self.store.temperature_view.assert_called_once()
        self.assertEqual(len(d["history"]),48)
        rows={r["id"]:r for r in d["collectors"]["rows"]}
        self.assertEqual(rows["temp_room"]["available"],95)
        self.assertEqual(rows["temp_outdoor"]["available"],94)
        self.assertEqual(rows["co_electric_kwh"]["available"],1)
        self.assertEqual(rows["dhw_electric_kwh"]["available"],1)
        self.assertEqual(d["collectors"]["as_of_utc"],AT)

    def test_stale_forecast_quality_never_attached_to_new_batch(self):
        self.status.update(forecast_input_quality={"paired_slots":42},forecast_input_quality_batch_id="old")
        self.store.forecast_view.return_value={"batch":{"forecast_id":"new","model_kind":"QUARTER_HOUR_CO_0.5.2","status":"RESEARCH_COMPLETE","issued_at_utc":AT},"steps":[]}
        d=self.get()
        self.assertNotIn("forecast_input_quality",d["status"])
        self.status.update(forecast_input_quality_batch_id="new")
        self.assertEqual(self.get()["status"]["forecast_input_quality"]["paired_slots"],42)

    def test_long_range_read_bounded(self):
        d=self.get(720)
        self.assertEqual(len(d["history"]),720)
        self.store.operation_rows.assert_called_once_with(END,days=30)

    def test_partial_sources_clear_and_preserve_others(self):
        self.store.forecast_view.side_effect=RuntimeError()
        self.store.temperature_view.return_value["channels"]["room"]={"available":None,"missing":None}
        self.power.archive.read.side_effect=RuntimeError()
        d=self.get()
        self.assertIsNone(d["forecast"])
        self.assertIn("forecast",d["errors"])
        self.assertEqual(d["balance"]["today"]["modes"]["co"]["ee_kwh"],.25)
        self.assertIsNone(d["balance"]["today"]["modes"]["dhw"]["ee_kwh"])
        self.assertIsNone(d["status"]["data"]["room_coverage"]["available_quarters"])
        self.assertEqual(d["status"]["data"]["room_coverage"]["shared_status"],"UNAVAILABLE")

    def test_javascript_refresh_scheduler(self):
        import shutil,subprocess
        from pathlib import Path
        node=shutil.which("node")
        if not node:self.skipTest("node unavailable")
        subprocess.run([node,str(Path(__file__).with_name("test_dashboard_ui.cjs"))],check=True,timeout=20)

    def test_api_contract_range_and_read_only(self):
        server=ThreadingHTTPServer(("127.0.0.1",0),make_handler(self.store,self.status,ZONE,allowed_ip="127.0.0.1",clock=lambda:AT,operation_power=self.power))
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        base=f"http://127.0.0.1:{server.server_port}/api/dashboard"
        with urlopen(base+"?hours=24") as response:d=json.load(response)
        self.assertEqual(d["contract"],"HP_DASHBOARD_V1")
        self.assertEqual(len(d["history"]),24)
        for q in ["hours=1","hours=24&hours=48","hours=","foo=24"]:
            with self.assertRaises(HTTPError) as err:urlopen(base+"?"+q)
            self.assertEqual(err.exception.code,400)
