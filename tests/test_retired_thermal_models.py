"""Production collectors must not execute or archive retired house models."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from ems_gpt_hp.thermal_worker import RadiationWorker
from ems_gpt_hp.thermal_radiation import GRACE
from ems_gpt_hp.garage_worker import GarageClimateWorker, GarageSettings, Q
from ems_gpt_hp.learning_app import Status
from ems_gpt_hp.learning_data import quarter_at
from ems_gpt_hp.weather_shadow import WeatherSettings
from ems_gpt_hp.thermal_common import MIN_TRAIN, MIN_BLOCKS, ROOM_RMSE_LIMIT, ROOM_MAX_LIMIT, MIN_IMPROVEMENT

AT=datetime(2027,1,2,12,tzinfo=timezone.utc)

class RetirementTests(TestCase):
    def status(self):
        s=Status();s.update(database='CONNECTED');return s

    def test_radiation_archives_missing_row_no_legacy_fit(self):
        opts=SimpleNamespace(thermal_calibration_enabled=True,weather=WeatherSettings(),history_days=1)
        status=self.status();store=Mock();history=Mock();provider=Mock()
        end=quarter_at(AT-GRACE); t=end-Q; value=(20,900,'a'*64)
        store.radiation.side_effect=[{}, {t:value}];provider.fetch.return_value={t:value}
        RadiationWorker(opts,history,store,status,Event(),provider=provider,clock=lambda:AT).tick()
        store.append_radiation.assert_called_once();store.append_run.assert_not_called();store.latest.assert_not_called()
        history.quarters.assert_not_called();store.minute_circuit.assert_not_called()
        report=status.get()['radiation_archive'];self.assertEqual(report['radiation_quarters'],1)
        self.assertFalse(report['actuation']);self.assertNotIn('latest',report);self.assertNotIn('thermal_calibration',status.get())

    def test_garage_recorder_recovery_no_retired_fit_or_preview(self):
        settings=GarageSettings(True,'sensor.garage_temperature','sensor.garage_humidity',AT-Q)
        opts=SimpleNamespace(garage=settings,history_days=7,thermal_calibration_enabled=True)
        status=self.status();archive=Mock();reader=Mock();history=Mock();thermal=Mock()
        climate={AT-Q:{'temperature':17.,'humidity':60.}}
        archive.read.side_effect=[{},climate];reader.units.return_value={'temperature','humidity'};reader.read.return_value=[('row',)]
        GarageClimateWorker(opts,archive,reader,history,thermal,status,Event(),clock=lambda:AT+timedelta(minutes=5)).tick()
        archive.append.assert_called_once();history.quarters.assert_not_called();self.assertFalse(thermal.mock_calls)
        self.assertEqual(status.get()['garage_climate']['temperature_quarters'],1)
        self.assertEqual(status.get()['garage_climate']['humidity_quarters'],1)
        self.assertNotIn('home_m2',status.get()['garage_climate']);self.assertNotIn('thermal_reference_v2',status.get())
        self.assertFalse(status.get()['garage_climate']['actuation'])

    def test_runtime_wires_only_active_collectors(self):
        source=Path('ems_gpt_hp/learning_app.py').read_text()
        self.assertIn('thermal=RadiationWorker(',source);self.assertIn('garage=GarageClimateWorker(',source)
        self.assertIn('multizone=MultiZoneWorker(',source)
        self.assertNotIn('thermal=ThermalWorker(',source);self.assertNotIn('garage=GarageWorker(',source)
        self.assertEqual((MIN_TRAIN,MIN_BLOCKS,ROOM_RMSE_LIMIT,ROOM_MAX_LIMIT,MIN_IMPROVEMENT),(672,2,.5,1.5,.1))

    def test_webui_has_only_current_house_model(self):
        html=Path('ems_gpt_hp/webui/index.html').read_text()
        for old in ('legacyHousePreview','legacyHouseParameters','legacySingleCalibration','legacyDualCalibration','refV2State','thermalResult','garageModelState'):
            self.assertNotIn(old,html)
        for active in ('zoneTraining','zoneValidationRows','zoneDayRows','fireTempChart','physicalStatus'):
            self.assertIn(active,html)
