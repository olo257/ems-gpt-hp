"""Regression coverage for bounded, append-only settlement recovery."""
from datetime import datetime, timedelta, timezone
import threading
import unittest
from unittest.mock import Mock

from ems_gpt_hp.core_settlement import LOOKBACK, SettlementWorker


class SettlementRecoveryWindowTests(unittest.TestCase):
    def test_collector_window_matches_seven_day_analysis(self):
        self.assertEqual(LOOKBACK, timedelta(hours=168))

    def test_worker_uses_default_168_hour_window_without_candidates(self):
        at = datetime(2026, 12, 29, 12, 7, tzinfo=timezone.utc)
        store = Mock()
        store.candidates.return_value = []
        store.summary.return_value = {}
        worker = SettlementWorker(
            True, store, Mock(), threading.Event(), clock=lambda: at
        )

        worker.tick()

        start, end, after = store.candidates.call_args.args
        self.assertEqual(end - start, timedelta(hours=168))
        self.assertEqual(after, end)
        store.archive.assert_not_called()

    def test_candidate_horizons_48_72_168_have_expected_quarter_counts(self):
        at = datetime(2026, 12, 29, 12, 7, tzinfo=timezone.utc)
        for hours, expected_slots in ((48, 192), (72, 288), (168, 672)):
            with self.subTest(hours=hours):
                store = Mock()
                store.candidates.return_value = []
                store.summary.return_value = {}
                worker = SettlementWorker(
                    True, store, Mock(), threading.Event(),
                    lookback=timedelta(hours=hours), clock=lambda: at
                )

                worker.tick()

                start, end, _ = store.candidates.call_args.args
                self.assertEqual(end - start, timedelta(hours=hours))
                self.assertEqual(int((end - start).total_seconds() // 900), expected_slots)

    def test_disabled_shadow_collector_does_not_read_or_write(self):
        store = Mock()
        worker = SettlementWorker(
            False, store, Mock(), threading.Event(),
            clock=lambda: datetime(2026, 12, 29, tzinfo=timezone.utc),
        )

        worker.tick()

        store.candidates.assert_not_called()
        store.read_slot.assert_not_called()
        store.archive.assert_not_called()


if __name__ == "__main__":
    unittest.main()
