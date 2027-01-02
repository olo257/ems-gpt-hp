from datetime import datetime, timedelta, timezone
from hashlib import sha256
from unittest import TestCase
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

from ems_gpt_hp.energy_forecast import CHANNELS, CONTRACT, profile
from ems_gpt_hp.hourly import SLOT
from ems_gpt_hp.learning_store import DBConfig
from ems_gpt_hp.model_shadow import ShadowStore, dump


ORIGIN = datetime(2027, 1, 3, 7, tzinfo=timezone.utc)
DECISION = ORIGIN + timedelta(minutes=3)
ZONE = ZoneInfo("Europe/Warsaw")


class EnergyForecastTests(TestCase):
    def test_profile_requires_causal_distinct_days_and_keeps_real_zero(self):
        heating, water = {}, {}
        for days, value in ((7, 0), (14, 1), (21, 2)):
            stamp = ORIGIN - timedelta(days=days)
            heating[stamp] = {"co_thermal_kwh": value, "co_thermal_kwh_recorded_at": stamp+SLOT}
            water[stamp] = {"dhw_electric_kwh": 0, "dhw_electric_kwh_recorded_at": stamp+SLOT}
        late = ORIGIN - timedelta(days=1)
        water[late] = {"dhw_electric_kwh": 3, "dhw_electric_kwh_recorded_at": DECISION+SLOT}
        weekday = ORIGIN - timedelta(days=2)
        water[weekday] = {"dhw_electric_kwh": 3, "dhw_electric_kwh_recorded_at": weekday+SLOT}
        report = profile(heating, water, ORIGIN, DECISION, ZONE)
        channels = report["channels"]
        self.assertEqual(channels["co_thermal_kwh"][0], 1)
        self.assertEqual(channels["dhw_electric_kwh"][0], 0)
        self.assertIsNone(channels["dhw_thermal_kwh"][0])
        self.assertIsNone(channels["dhw_electric_kwh"][96])  # weekday lacks evidence
        self.assertTrue(all(len(values)==192 for values in channels.values()))

    def test_archive_uses_only_energy_issued_before_target(self):
        energy = {"contract": CONTRACT, "origin_utc": ORIGIN.isoformat(),
                  "channels": {key: [.25]*192 for key in CHANNELS}}
        raw = dump(energy)
        connection = MagicMock()
        cursor = connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [{
            "origin_utc": ORIGIN, "finished_at_utc": DECISION,
            "profile_json": raw, "profile_sha": sha256(raw.encode()).hexdigest(),
        }]
        store = ShadowStore(DBConfig("localhost",3306,"ems_gpt","hp","test",False))
        store.connection = connection
        values = store.execution_energy_forecasts("site", ORIGIN, ORIGIN+timedelta(days=7))
        self.assertNotIn(ORIGIN, values)
        self.assertEqual(values[ORIGIN+SLOT], dict.fromkeys(CHANNELS,.25))
        self.assertEqual(len(values),191)
        cursor.fetchall.return_value[0]["profile_sha"]="bad"
        with self.assertRaisesRegex(ValueError,"energy profile integrity"):
            store.execution_energy_forecasts("other", ORIGIN, ORIGIN+timedelta(days=7))
