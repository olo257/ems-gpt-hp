import unittest
from datetime import datetime, timezone, timedelta
from ems_gpt_hp.fireplace_detection import detect_fireplace
from ems_gpt_hp.multizone import ZoneSettings
from ems_gpt_hp.data import SLOT

class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.end=datetime(2027,1,2,12,tzinfo=timezone.utc)
        self.ids=tuple("sensor."+str(i) for i in range(7))
        self.settings=ZoneSettings(room_areas=(13.8,11.5,11.5))

    def result(self,values,missing=()):
        stamps=[self.end-(len(values)-i)*SLOT for i in range(len(values))]
        data={t:dict(zip(self.ids,v)) for i,(t,v) in enumerate(zip(stamps,values)) if i not in missing}
        return detect_fireplace(data,self.ids,self.settings,self.end)

    def test_constant_offset_is_not_fireplace(self):
        r=self.result([[25,26,18,23,23]]*10)
        self.assertEqual(r["latest"]["state"],"NO_LOCAL_SIGNAL")
        self.assertGreater(r["latest"]["delta_c"],3)
        self.assertEqual(len(r["points"]),192)

    def test_local_heat_and_retained_heat(self):
        vals=[[22+i*.2,23+i*.18,18,22,22] for i in range(8)]
        r=self.result(vals)
        self.assertEqual(r["latest"]["state"],"LOCAL_HEATING")
        r=self.result(vals+[vals[-1]]*6)
        self.assertEqual(r["latest"]["state"],"RETAINED_HEAT")
        self.assertEqual(r["complete_quarters"],14)

    def test_uniform_heat_or_one_cold_room_not_fireplace(self):
        for v in ([[22+i*.2,23+i*.2,18+i*.2,22+i*.2,22+i*.2] for i in range(8)],
                  [[22,23,18-i*.5,22,22] for i in range(8)],
                  [[22+i*.5,23,18,22,22] for i in range(8)]):
            self.assertEqual(self.result(v)["latest"]["state"],"NO_LOCAL_SIGNAL")

    def test_one_room_warming_like_day_is_ambiguous(self):
        vals=[[22+i*.2,23+i*.2,18,22+i*.2,22] for i in range(8)]
        self.assertEqual(self.result(vals)["latest"]["state"],"MIXED_HEATING")

    def test_window_signature_and_gap(self):
        vals=[[25-i*.2,26-i*.2,18,22,22] for i in range(8)]
        self.assertEqual(self.result(vals)["latest"]["state"],"LOCAL_COOLING")
        r=self.result(vals,missing=(6,))
        self.assertEqual(r["latest"]["state"],"INSUFFICIENT_DATA")
        self.assertIsNone(r["points"][-2]["delta_c"])

    def test_missing_latest_not_stale_heat(self):
        vals=[[22+i*.2,23+i*.2,18,22,22] for i in range(8)]
        r=self.result(vals,missing=(7,))
        self.assertEqual(r["latest"]["state"],"INSUFFICIENT_DATA")
        self.assertIsNone(r["latest"]["day_c"])

    def test_observations_do_not_require_garage_or_bath(self):
        vals=[[22+i*.2,23+i*.2,18,22,22] for i in range(8)]
        r=self.result(vals)
        self.assertEqual(r["latest"]["state"],"LOCAL_HEATING")
        self.assertTrue(r["research_only"]);self.assertFalse(r["actuation"])

class DetectionWorkerTests(unittest.TestCase):
    def test_detector_operates_before_irradiance_grace_and_without_calibration(self):
        from types import SimpleNamespace
        from threading import Event
        from unittest.mock import patch, Mock
        from ems_gpt_hp.multizone_worker import MultiZoneWorker
        now=datetime(2027,1,2,12,5,tzinfo=timezone.utc)
        ids=tuple("sensor."+str(i) for i in range(7))
        settings=ZoneSettings(True,ids[1:6],room_areas=(13.8,11.5,11.5))
        opts=SimpleNamespace(multizone=settings,shared_temperature_from=now-timedelta(days=1),
            garage=SimpleNamespace(enabled=True,temperature_entity=ids[-1]),entities={"room":ids[0]},
            thermal_calibration_enabled=False,weather=SimpleNamespace(enabled=False),history_days=7)
        status={"database":"CONNECTED"}
        history=SimpleNamespace(connection=Mock())
        store=Mock()
        worker=MultiZoneWorker(opts,history,store,status,Event(),clock=lambda:now)
        end=now.replace(minute=0)
        data={end-(8-i)*SLOT:dict(zip(ids,[22+i*.2,23+i*.2,18,22,22])) for i in range(8)}
        with patch("ems_gpt_hp.multizone_worker.read_temperatures",return_value=data) as read:
            # Status in production exposes get() without arguments.
            class Status(dict):
                def get(self):return self
            worker.status=Status(status)
            worker.tick()
            self.assertEqual(read.call_args.args[-1],end)
        result=worker.status["multizone"]
        self.assertEqual(result["state"],"CALIBRATION_DISABLED")
        self.assertEqual(result["fireplace_detection"]["latest"]["state"],"LOCAL_HEATING")
        store.latest.assert_not_called()
        store.append_run.assert_not_called()
