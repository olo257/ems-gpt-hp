import json
import tempfile
import threading
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import Mock, patch
from ems_gpt_hp.settlement_checkpoint import SettlementCheckpoint
from ems_gpt_hp.core_settlement import SettlementWorker, SettlementStore, Missing, LOOKBACK, Q, verified_trace, reconcile
from ems_gpt_hp.thermal_calibration import retry_probe_due,retry_data_ready,_fit
from ems_gpt_hp.learning_app import Status
from test_core_settlement import fixture
from test_core_economic_replay import payload
from test_core_replay_archive import raw,ATTEMPT,RUN
from contextlib import contextmanager

START=datetime(2027,1,1,8,0,tzinfo=timezone.utc)

class DurableDiagnostics(unittest.TestCase):
    def test_checkpoint_roundtrip_and_restart(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"checkpoint.json";cp=SettlementCheckpoint(path)
            stamp=START-Q
            cp.save(stamp,{stamp:("FORECAST_CHANGED",("forecast_load_kwh","forecast_pv_total_kwh"))})
            store=Mock();store.candidates.return_value=[];store.summary.return_value={}
            store.coverage_stamps.return_value=({stamp},set())
            status=Status()
            w=SettlementWorker(True,store,status,threading.Event(),clock=lambda:START+timedelta(minutes=7),checkpoint=SettlementCheckpoint(path))
            self.assertEqual(w.cursor,stamp)
            w.tick()
            self.assertEqual(status.get()["core_settlement"]["coverage_168h"]["rejected_slots"],1)
            store.coverage_stamps.return_value=({stamp},{stamp})
            w.next=None;w.tick()
            self.assertEqual(SettlementCheckpoint(path).load()[1],{})
    def test_corrupt_checkpoint_fails_open(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"checkpoint.json";path.write_text("{bad")
            w=SettlementWorker(True,Mock(),Status(),threading.Event(),checkpoint=SettlementCheckpoint(path))
            self.assertEqual(w.checkpoint_state,"UNAVAILABLE")
            self.assertEqual(w.reason_slots,{})
    def test_trace_cache_preserves_integrity_and_reconcile(self):
        # Store SQL query is mocked; verified bytes still read each time.
        store=SettlementStore(Mock())
        cur=Mock();cur.fetchall.return_value=[{"attempt_id":ATTEMPT}]
        conn=Mock();conn.cursor.return_value.__enter__=Mock(return_value=cur)
        conn.cursor.return_value.__exit__=Mock(return_value=False)
        @contextmanager
        def connection():yield conn
        store.connection=connection
        body=raw(payload())
        with patch("ems_gpt_hp.core_settlement.ReplayArchive") as archive, patch("ems_gpt_hp.core_settlement.verified_trace",wraps=verified_trace) as validate:
            a=archive.return_value;a.read_verified.return_value=body
            trace=store.trace_for(RUN)
            self.assertIs(store.trace_for(RUN),trace)
            self.assertEqual(a.read_verified.call_count,2)
            self.assertEqual(validate.call_count,1)
            h,s,p,expected=fixture()
            self.assertEqual(reconcile(h,s,p,trace),reconcile(h,s,p,expected))
            a.read_verified.side_effect=ValueError("archive integrity mismatch")
            with self.assertRaises(ValueError):store.trace_for(RUN)
            a.read_verified.side_effect=None;a.read_verified.return_value=b'{}'
            with self.assertRaises(Missing):store.trace_for(RUN)
            self.assertEqual(validate.call_count,2)
    def test_adaptive_retry_does_not_change_acceptance_threshold(self):
        latest={"finished_at_utc":START.isoformat(),"window_end_utc":START.isoformat(),"accepted":False,"usable_input_quarters":100}
        self.assertFalse(retry_probe_due(latest,START+timedelta(hours=5)))
        at=START+timedelta(hours=6)
        self.assertTrue(retry_probe_due(latest,at))
        self.assertFalse(retry_probe_due(latest,at,at-timedelta(minutes=30)))
        self.assertFalse(retry_probe_due(dict(latest,accepted=True),at))
        stamps={START+i*Q for i in range(23)}
        self.assertFalse(retry_data_ready(latest,stamps))
        self.assertTrue(retry_data_ready(latest,stamps|{START+23*Q}))
        self.assertTrue(retry_data_ready(latest,{START-(i+1)*Q for i in range(124)}))
    def test_fit_diagnostic_not_acceptance(self):
        d={}
        self.assertIsNone(_fit([((0,0,0,1,0),0)]*10,.5,d))
        self.assertEqual(d,{"NO_FEATURE_VARIATION":1})
