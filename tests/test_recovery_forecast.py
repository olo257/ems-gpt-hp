import threading
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from ems_gpt_hp.learning_app import ResearchWorker, Status, Options, recovery_forecast_due
from ems_gpt_hp.learning_store import DBConfig, Store

UTC = timezone.utc
ORIGIN = datetime(2026, 12, 27, 8, 15, tzinfo=UTC)
ENTITIES = {
    "outdoor": "sensor.outdoor", "inlet": "sensor.inlet", "outlet": "sensor.outlet",
    "flow": "sensor.flow", "freq": "sensor.freq", "heat": "sensor.heat",
    "electric": "sensor.electric", "dhw": "sensor.dhw", "cool": "sensor.cool",
    "room": "sensor.room", "rh": "sensor.rh", "garden": "sensor.garden",
    "pv": "sensor.pv", "wind": "sensor.wind", "defrosting_state": "switch.defrost",
    "threeway_valve_state": "sensor.threeway", "twoway_valve_state": "sensor.twoway",
    "internal_heater_state": "binary_sensor.internal",
    "external_heater_state": "binary_sensor.external",
    "force_heater_state": "binary_sensor.force",
}


def options():
    return Options(
        database=DBConfig("localhost", 3306, "ems_gpt", "hp", "test", False),
        timezone=ZoneInfo("Europe/Warsaw"), history_days=40,
        learning_interval_hours=24, forecast_interval_hours=6, entities=ENTITIES,
    )


class TestRecoveryForecastPolicy(unittest.TestCase):
    def test_comparison_thresholds_one_four_and_twenty_four(self):
        for recovered, expected in ((1, (True, False, False)),
                                    (4, (True, True, False)),
                                    (24, (True, True, True))):
            actual = tuple(recovery_forecast_due(recovered, 0, threshold)
                           for threshold in (1, 4, 24))
            self.assertEqual(actual, expected)

    def test_recovery_delta_accumulates_until_threshold(self):
        self.assertFalse(recovery_forecast_due(3, 0, 4))
        self.assertTrue(recovery_forecast_due(4, 0, 4))
        self.assertFalse(recovery_forecast_due(7, 4, 4))
        self.assertTrue(recovery_forecast_due(8, 4, 4))

    def test_complete_existing_forecast_recomputed_after_four_quarters(self):
        store = Mock()
        store.materialize.return_value = {"caught_up": True, "processed": 0}
        store.latest_run.return_value = {
            "finished_at_utc": ORIGIN - timedelta(minutes=15),
            "status": "RESEARCH_COMPLETE",
        }
        store.latest_forecast_batch.return_value = {
            "issued_at_utc": ORIGIN - timedelta(minutes=15),
            "model_kind": "QUARTER_HOUR_CO_0.5.2",
            "status": "RESEARCH_COMPLETE",
        }
        store.quarters.return_value = []
        store.forecast_quarters.return_value = []
        status = Status()
        status.update(
            database="CONNECTED",
            finalized_minute_utc=(ORIGIN - timedelta(minutes=1)).isoformat(),
            recovery_imported={"quarters": 4, "hours": 0},
        )
        worker = ResearchWorker(
            options(), store, status, threading.Event(), clock=lambda: ORIGIN,
        )
        worker.recovery_quarters = 4
        worker.seed_learning_checked = True
        worker.seed_forecast_checked = True

        report = {"status": "INSUFFICIENT_HISTORY", "steps": []}
        with patch("ems_gpt_hp.learning_app.evaluate_quarterly",
                   return_value=report) as evaluate:
            worker.tick()

        evaluate.assert_called_once()
        store.record_forecast.assert_called_once_with(report, ORIGIN)
        self.assertEqual(worker.forecast_recovery_quarters, 4)

    def test_forecast_batch_writer_only_appends(self):
        statements = []

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, query, args):
                statements.append(query)

        class Connection:
            def cursor(self):
                return Cursor()

        store = Store(DBConfig("localhost", 3306, "ems_gpt", "hp", "test", False))
        store.connection = lambda: nullcontext(Connection())
        steps = [{
            "start_utc": (ORIGIN + i * timedelta(minutes=15)).isoformat(),
            "candidate_kwh": 0.1, "core_proxy_kwh": 0.1,
            "persistence_24h_mean_kwh": 0.1,
        } for i in range(192)]

        store.record_forecast({"status": "RESEARCH_COMPLETE", "steps": steps}, ORIGIN)

        self.assertEqual(len(statements), 193)
        self.assertTrue(all(query.lstrip().upper().startswith("INSERT")
                            for query in statements))
        self.assertFalse(any("UPDATE" in query.upper() or "DELETE" in query.upper()
                             for query in statements))


if __name__ == "__main__":
    unittest.main()
