import unittest
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ems_gpt_hp.data import SLOT
from ems_gpt_hp.multizone import ZoneSettings, evaluate_zones
from ems_gpt_hp.multizone_worker import MultiZoneWorker
from ems_gpt_hp.thermal_radiation import GRACE


class Status(dict):
    def get(self):
        return self


class MultiZoneRetryTests(unittest.TestCase):
    def setUp(self):
        self.ids = tuple(f"sensor.zone_{i}" for i in range(7))
        self.end = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)
        self.at = self.end + GRACE
        self.start = self.end - timedelta(days=14)
        self.stamps = [self.end - i * SLOT for i in range(120, 0, -1)]
        self.measured = {}
        self.raw = {}
        self.radiation = {}
        self.minute_heat = {}
        self.latest = None
        self.attempts = []
        self.add_complete(self.stamps)
        self.store = Mock()
        self.store.latest.side_effect = lambda *a, **k: self.latest
        self.store.append_run.side_effect = self.append_run
        self.store.radiation.side_effect = lambda site, start, end: {
            t: v for t, v in self.radiation.items() if start <= t < end
        }
        self.store.minute_circuit.side_effect = lambda start, end: {
            t: v for t, v in self.minute_heat.items() if start <= t < end
        }
        self.history = SimpleNamespace(connection=Mock(), quarters=Mock(side_effect=self.read_history))
        self.status = Status(database="CONNECTED")
        self.opts = SimpleNamespace(
            multizone=ZoneSettings(True, self.ids[1:6]),
            shared_temperature_from=self.start - timedelta(days=1),
            garage=SimpleNamespace(
                enabled=True, temperature_entity=self.ids[-1],
                from_utc=self.start - timedelta(days=1),
            ),
            entities={"room": self.ids[0], "outdoor": "sensor.out"},
            timezone="Europe/Warsaw", thermal_calibration_enabled=True,
            weather=SimpleNamespace(enabled=True), history_days=14,
            fireplace=SimpleNamespace(enabled=False), learning_interval_hours=24,
        )
        self.worker = self.make_worker()
        self.enterContext(patch("ems_gpt_hp.multizone_worker.site_key", return_value="site"))
        self.enterContext(patch("ems_gpt_hp.multizone_worker.read_temperatures",
                                side_effect=lambda *a: self.measured))
        self.fit = self.enterContext(patch("ems_gpt_hp.multizone_worker.evaluate_zones",
                                           wraps=evaluate_zones))

    def make_worker(self):
        return MultiZoneWorker(self.opts, self.history, self.store, self.status, Event(),
                               clock=lambda: self.at)

    def add_complete(self, stamps):
        for t in stamps:
            self.measured[t] = dict.fromkeys(self.ids, 21.)
            self.raw[t] = dict(slot_start_utc=t, outdoor=4., wind=2., mode="HEAT",
                               signed_water_proxy_kw=2.)
            self.radiation[t] = (0., 900, "a" * 64)

    def read_history(self, end, days, *, historical_temperature):
        self.assertTrue(historical_temperature)
        start = end - timedelta(days=days)
        return [r for t, r in sorted(self.raw.items()) if start <= t < end]

    def append_run(self, scope, report, finished):
        self.attempts.append(report)
        self.latest = {**report, "finished_at_utc": finished.isoformat()}

    def tick(self, minutes=0):
        self.at += timedelta(minutes=minutes)
        self.worker.tick()
        self.assertEqual(self.status["multizone"]["state"], "IDLE")

    def complete_in_fit(self):
        return sum(day["all_inputs"] for day in self.attempts[-1]["daily_local"].values())

    def test_irradiance_backfill_threshold_23_then_24_and_no_repeat_after_restart(self):
        missing = {t: self.radiation.pop(t) for t in self.stamps[10:34]}
        self.tick()
        self.assertEqual(self.complete_in_fit(), 96)
        for t in list(missing)[:23]:
            self.radiation[t] = missing[t]
        self.tick(60)
        self.fit.assert_called_once()
        last = next(reversed(missing))
        self.radiation[last] = missing[last]
        self.tick(15)
        self.assertEqual(self.history.quarters.call_count, 2)
        self.tick(45)
        self.assertEqual(self.fit.call_count, 2)
        self.assertEqual(self.complete_in_fit(), 120)
        self.assertTrue(self.latest["research_only"])
        self.assertFalse(self.latest["actuation"])
        self.worker = self.make_worker()
        self.tick(15)
        self.assertEqual(self.fit.call_count, 2)

    def test_heat_backfill_from_archive_or_minute_fallback(self):
        fallback, recovered = self.stamps[8:20], self.stamps[20:32]
        for t in fallback + recovered:
            self.raw[t]["signed_water_proxy_kw"] = None
        self.tick()
        self.assertEqual(self.complete_in_fit(), 96)
        self.minute_heat.update(dict.fromkeys(fallback, 0.))
        for t in recovered:
            self.raw[t]["signed_water_proxy_kw"] = -2.
        self.tick(60)
        self.assertEqual(self.fit.call_count, 2)
        self.assertEqual(self.complete_in_fit(), 120)
        self.assertEqual(self.store.minute_circuit.call_count, 2)

    def test_temperature_and_irradiance_must_complete_the_same_quarters(self):
        for t in self.stamps[:24]:
            self.measured[t].pop(self.ids[-1])
            self.radiation.pop(t)
        self.tick()
        for t in self.stamps[:24]:
            self.measured[t][self.ids[-1]] = 21.
        self.tick(60)
        self.fit.assert_called_once()
        for t in self.stamps[:24]:
            self.radiation[t] = (0., 900, "b" * 64)
        self.tick(60)
        self.assertEqual(self.fit.call_count, 2)

    def test_input_rejections_match_the_evaluator(self):
        for t in self.stamps[:24]:
            self.raw[t]["signed_water_proxy_kw"] = None
        self.tick()
        for t in self.stamps[:24]:
            self.minute_heat[t] = 0.
        self.raw[self.stamps[0]]["outdoor_source"] = "NEIGHBOR_MEAN_15M_V1"
        self.raw[self.stamps[1]]["wind"] = None
        self.minute_heat[self.stamps[2]] = 31.
        self.radiation[self.stamps[3]] = (float("nan"), 900, "a" * 64)
        self.tick(60)
        self.fit.assert_called_once()
        self.raw[self.stamps[0]].pop("outdoor_source")
        self.raw[self.stamps[1]]["wind"] = 0.
        self.minute_heat[self.stamps[2]] = 0.
        self.radiation[self.stamps[3]] = (0., 900, "a" * 64)
        self.tick(60)
        self.assertEqual(self.fit.call_count, 2)
        self.assertEqual(self.complete_in_fit(), 120)

    def test_backfill_counts_even_as_old_coverage_leaves_the_window(self):
        self.add_complete([self.start + i * SLOT for i in range(24)])
        missing = {t: self.radiation.pop(t) for t in self.stamps[:24]}
        self.tick()
        self.assertEqual(self.complete_in_fit(), 120)
        self.latest["accepted"] = True
        self.radiation.update(missing)
        self.tick(375)
        self.assertEqual(self.fit.call_count, 2)
        self.assertEqual(self.complete_in_fit(), 120)

    def test_ordinary_new_quarters_preserve_accepted_cadence(self):
        self.tick()
        self.latest["accepted"] = True
        self.add_complete([self.end + i * SLOT for i in range(24)])
        self.tick(360)
        self.fit.assert_called_once()
        self.tick(18 * 60)
        self.assertEqual(self.fit.call_count, 2)

    def test_legacy_rejected_report_establishes_coverage_at_next_scheduled_run(self):
        self.latest = {"finished_at_utc": self.at.isoformat(), "accepted": False,
                       "complete_temperature_quarters": len(self.stamps)}
        self.tick(60)
        self.history.quarters.assert_not_called()
        self.tick(300)
        self.fit.assert_called_once()
        self.assertIn("complete_input_coverage", self.latest)

    def test_probe_reuses_prepared_input_for_the_fit(self):
        from ems_gpt_hp.multizone import prepare_zone_inputs

        with patch("ems_gpt_hp.multizone_worker.prepare_zone_inputs", wraps=prepare_zone_inputs) as prepare:
            self.tick()
        prepare.assert_called_once()
        self.assertEqual(self.complete_in_fit(), 120)
        self.assertIsNotNone(self.fit.call_args.kwargs["prepared"])
