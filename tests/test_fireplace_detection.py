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
            garage=SimpleNamespace(enabled=True,temperature_entity=ids[-1],from_utc=now-timedelta(days=1,minutes=5)),entities={"room":ids[0]},timezone="Europe/Warsaw",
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

    def test_pre_activation_garage_excluded_from_calibration_but_not_others(self):
        from types import SimpleNamespace
        from threading import Event
        from unittest.mock import patch, Mock
        from ems_gpt_hp.multizone_worker import MultiZoneWorker
        now=datetime(2027,1,2,12,5,tzinfo=timezone.utc)
        end=now.replace(minute=0)-timedelta(hours=3)
        cutover=end-2*SLOT
        ids=tuple("sensor."+str(i) for i in range(7))
        settings=ZoneSettings(True,ids[1:6],labels=(("room1","Study"),))
        opts=SimpleNamespace(multizone=settings,shared_temperature_from=end-timedelta(days=2),
            garage=SimpleNamespace(enabled=True,temperature_entity=ids[-1],from_utc=cutover),
            entities={"room":ids[0],"outdoor":"sensor.out"},timezone="Europe/Warsaw",
            thermal_calibration_enabled=True,weather=SimpleNamespace(enabled=True),history_days=7,
            fireplace=SimpleNamespace(enabled=False),learning_interval_hours=24)
        class Status(dict):
            def get(self):return self
        status=Status(database="CONNECTED")
        history=SimpleNamespace(connection=Mock(),quarters=Mock(return_value=[]))
        store=Mock();store.latest.return_value=None;store.radiation.return_value={}
        worker=MultiZoneWorker(opts,history,store,status,Event(),clock=lambda:now)
        data={end-i*SLOT:{e:20. for e in ids} for i in (1,2,3,4)}
        with patch("ems_gpt_hp.multizone_worker.read_temperatures",return_value=data),patch("ems_gpt_hp.multizone_worker.site_key",return_value="test"),patch("ems_gpt_hp.multizone_worker.evaluate_zones",return_value={}) as evaluate:
            worker.tick()
            measurements=evaluate.call_args.args[5]
            self.assertNotIn(ids[-1],measurements[end-3*SLOT])
            self.assertIn(ids[0],measurements[end-3*SLOT])
            self.assertIn(ids[-1],measurements[cutover])
        out=status["multizone"]
        self.assertEqual(out["complete_temperature_quarters"],2)
        self.assertEqual(out["coverage"]["garage"],2)
        self.assertEqual(out["sensor_labels"],{"room1":"Study"})
        self.assertEqual(sum(out["daily_complete_temperatures"].values()),2)
        self.assertIsNotNone(out["fireplace_detection"])

    def test_production_options_full_worker_tick_and_report(self):
        """Use real Options, Status, Recorder row decoding, model and report boundary."""
        from types import SimpleNamespace
        from threading import Event
        from unittest.mock import Mock, MagicMock
        from zoneinfo import ZoneInfo
        from test_learning_app import options
        from ems_gpt_hp.learning_app import Status
        from ems_gpt_hp.multizone_worker import MultiZoneWorker
        from ems_gpt_hp.multizone import CONTRACT
        from ems_gpt_hp.shared_temperature import SOURCE
        from ems_gpt_hp.thermal_radiation import GRACE
        from ems_gpt_hp.thermal_calibration import MIN_TRAIN, MIN_BLOCKS, ROOM_RMSE_LIMIT, ROOM_MAX_LIMIT, MIN_IMPROVEMENT
        from ems_gpt_hp.learning_data import sqltime
        now=datetime(2027,1,2,3,20,tzinfo=timezone.utc)
        first=datetime(2027,1,1,22,30,tzinfo=timezone.utc)
        cutover=first+2*SLOT  # midnight local
        opts=options(shared_temperature_from_utc="2027-01-01T00:00:00Z",
            thermal_garage_enabled=True,thermal_garage_temperature_entity="sensor.garage_t",
            thermal_garage_humidity_entity="sensor.garage_rh",thermal_garage_from_utc=cutover.isoformat(),
            thermal_multizone_enabled=True,thermal_calibration_enabled=True,
            **{"thermal_zone_"+k+"_entity":"sensor.zone_"+k for k in ("dining","room1","room2","room3","bath")})
        self.assertIsInstance(opts.timezone,ZoneInfo)
        ids=opts.multizone.ids(opts.entities["room"],opts.garage.temperature_entity)
        stamps=[first+i*SLOT for i in range(7)]
        source_rows=[dict(entity_id=e,slot_start_utc=sqltime(t),temperature_c=21.,
            source=("NEIGHBOR_MEAN_15M_V1" if t==stamps[4] and e==ids[-1] else SOURCE),
            recorded_at_utc=sqltime(t+SLOT)) for t in stamps for e in ids]
        # Real shared-temperature decoding, including explicit exclusion of estimates.
        connection=MagicMock()
        cur=connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=source_rows
        raw=[dict(slot_start_utc=t,room=21.,outdoor=2.,wind=3.,mode="HEAT",signed_water_proxy_kw=2.) for t in stamps]
        history=SimpleNamespace(connection=connection,quarters=Mock(return_value=raw))
        archived={}
        store=Mock()
        store.radiation.return_value={t:(0.,900,"a"*64) for t in stamps}
        store.minute_circuit.return_value={}
        store.latest.side_effect=lambda scope,contract: archived.get((scope,contract))
        def append(scope,report,finished):
            archived[(scope,report["contract"])]={**report,"finished_at_utc":finished.isoformat()}
        store.append_run.side_effect=append
        status=Status();status.update(database="CONNECTED")
        worker=MultiZoneWorker(opts,history,store,status,Event(),clock=lambda:now)
        worker.tick()
        result=status.get()["multizone"]
        self.assertEqual(result["state"],"IDLE",result.get("error_code"))
        self.assertEqual(result["complete_temperature_quarters"],4)
        self.assertEqual(result["coverage"]["garage"],4)
        self.assertEqual(result["daily_complete_temperatures"],{"2027-01-01":0,"2027-01-02":4})
        report=result["latest"]
        self.assertEqual(report["contract"],CONTRACT)
        self.assertEqual(report["status"],"INSUFFICIENT_HISTORY")
        self.assertFalse(report["accepted"]);self.assertFalse(report["actuation"])
        self.assertEqual(report["training_pairs"],0)
        self.assertEqual(report["daily_local"]["2027-01-02"]["all_inputs"],4)
        self.assertEqual(report["thresholds"],dict(training_pairs=MIN_TRAIN,blocks_per_horizon=MIN_BLOCKS,
            rmse_c=ROOM_RMSE_LIMIT,max_abs_c=ROOM_MAX_LIMIT,minimum_improvement_pct=MIN_IMPROVEMENT*100))
        self.assertEqual(report["complete_temperature_quarters"],4)
        store.append_run.assert_called_once()
        history.quarters.assert_called_once_with(stamps[-1]+SLOT,opts.history_days,historical_temperature=True)
        worker.tick()
        store.append_run.assert_called_once()
        self.assertEqual(status.get()["multizone"]["latest"]["status"],"INSUFFICIENT_HISTORY")
