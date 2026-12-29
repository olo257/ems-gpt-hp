"""Filesystem durability and negative tests of the MariaDB outbox."""
import json
from datetime import timedelta
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from ems_gpt_hp.learning_app import Collector, SQLWriter, Status
from ems_gpt_hp.learning_spool import FileSpool, SpoolFull
from test_learning_app import START, MAPPING, minutes, options, states

class OutboxTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.path=Path(tmp.name)/'outbox'
        self.spool=FileSpool(self.path)

    def test_roundtrip_exact_payload_original_timestamps_and_privacy(self):
        sample=minutes(n=1)[0]
        self.spool.append(START,sample)
        file=next(self.path.glob('*-sample.json'))
        self.assertEqual(file.stat().st_mode & 0o777,0o600)
        self.assertEqual(FileSpool(self.path).peek(),(START,sample))
        self.assertEqual(json.loads(file.read_text())['sample']['captured_at_utc'],sample['captured_at_utc'].isoformat())
        self.assertNotIn('password',file.read_text());self.assertNotIn('SUPERVISOR_TOKEN',file.read_text())

    def test_gap_marker_is_not_a_sample(self):
        self.spool.append(START,None)
        self.assertEqual(self.spool.view()['pending_samples'],0)
        self.assertEqual(self.spool.view()['pending_minutes'],1)
        self.assertEqual(self.spool.peek(),(START,None))
        store=Mock();s=Status(self.spool)
        SQLWriter(options(),store,self.spool,s,threading.Event(),clock=lambda:START).tick()
        store.add_sample.assert_not_called();self.assertEqual(s.get()['finalized_minute_utc'],START.isoformat())
        self.assertEqual(FileSpool(self.path).last_attempted(),START)

    def test_outbox_full_never_evicts(self):
        spool=FileSpool(self.path,capacity=1)
        spool.append(START,minutes(n=1)[0])
        with self.assertRaises(SpoolFull):spool.append(START+timedelta(minutes=1),None)
        self.assertEqual(spool.view()['status'],'FULL');self.assertEqual(spool.peek()[0],START)
        spool.acknowledge(START)
        spool.append(START+timedelta(minutes=1),None)
        self.assertEqual(spool.peek()[0],START+timedelta(minutes=1))

    def test_duplicate_and_out_of_order_rejected(self):
        self.spool.append(START,minutes(n=1)[0])
        self.spool.append(START+timedelta(minutes=1),None)
        with self.assertRaises(ValueError):self.spool.acknowledge(START+timedelta(minutes=1))
        with self.assertRaises(ValueError):self.spool.append(START,None)
        self.assertIsNotNone(self.spool.peek()[1])

    def test_acknowledged_samples_are_retained_for_restore_reconciliation(self):
        sample=minutes(n=1)[0]
        self.spool.append(START,sample)
        self.spool.acknowledge(START)
        self.assertEqual(self.spool.view()['pending_minutes'],0)
        self.assertEqual(list(self.path.glob('*-sample.json')),[])
        self.assertEqual(FileSpool(self.path).acknowledged_samples(),[(START,sample)])

    def test_checkpointed_sample_survives_restart_before_archive_move(self):
        sample=minutes(n=1)[0]
        self.spool.append(START,sample)
        original=Path.unlink
        def fail_checkpoint_cleanup(path,*args,**kwargs):
            if path.name.endswith('-sample.json'):raise OSError('simulated interruption')
            return original(path,*args,**kwargs)
        # Simulate the legacy checkpoint plus a sample file left at the root.
        from ems_gpt_hp.learning_spool import _atomic_json
        _atomic_json(self.spool.checkpoint,{'minute':START.isoformat()})
        with patch.object(Path,'unlink',fail_checkpoint_cleanup):
            restored=FileSpool(self.path)
        self.assertEqual(restored.view()['pending_minutes'],0)
        self.assertEqual(restored.acknowledged_samples(),[(START,sample)])

    def test_restart_cleans_only_unpublished_temporary(self):
        self.spool.append(START,minutes(n=1)[0]);(self.path/'.tmp-unpublished').write_text('{')
        restored=FileSpool(self.path)
        self.assertEqual(restored.view()['pending_samples'],1)
        self.assertFalse((self.path/'.tmp-unpublished').exists())

    def test_ack_storage_error_retains_sample_and_does_not_finalize(self):
        self.spool.append(START,minutes(n=1)[0]);s=Status(self.spool);store=Mock()
        with patch('ems_gpt_hp.learning_spool._atomic_json',side_effect=OSError('private path')):
            with self.assertLogs('ems-gpt-hp','WARNING') as logs:
                SQLWriter(options(),store,self.spool,s,threading.Event(),clock=lambda:START).tick()
        self.assertNotIn('private path',str(logs.output));self.assertIsNone(s.get()['finalized_minute_utc'])
        self.assertEqual(s.get()['writer_error_code'],'SPOOL_ACK_FAILED');self.assertEqual(self.spool.view()['status'],'ERROR')
        self.assertEqual(FileSpool(self.path).peek()[0],START)

    def test_disk_fault_is_visible_without_fake_success(self):
        s=Status(self.spool);c=Collector(options(),self.spool,s,threading.Event(),token='test',
                                          state_reader=lambda *_:states(START),clock=lambda:START)
        with patch('ems_gpt_hp.learning_spool._atomic_json',side_effect=OSError('secret path')):
            with self.assertLogs('ems-gpt-hp','WARNING') as logs:c.tick()
        self.assertNotIn('secret path',str(logs.output));self.assertIsNone(s.get()['last_success_utc'])
        self.assertEqual(s.get()['last_error_code'],'SPOOL_WRITE_FAILED');self.assertEqual(s.get()['missed_minutes'],1)

    def test_corrupted_pending_head_stops_replay_no_skip(self):
        self.spool.append(START,minutes(n=1)[0]);self.spool.append(START+timedelta(minutes=1),None)
        next(self.path.glob('*-sample.json')).write_text('invalid')
        store=Mock();s=Status(self.spool)
        with self.assertLogs('ems-gpt-hp','WARNING'):
            SQLWriter(options(),store,self.spool,s,threading.Event(),clock=lambda:START).tick()
        self.assertEqual(s.get()['writer_error_code'],'SPOOL_READ_FAILED');self.assertIsNone(s.get()['finalized_minute_utc'])
        self.assertEqual(self.spool.view()['pending_minutes'],2);store.add_sample.assert_not_called()

    def test_future_or_relabelled_timestamps_are_rejected(self):
        row=minutes(n=1)[0]
        for bad in [{**row,'captured_at_utc':START+timedelta(minutes=1)}, {**row,'minute_start_utc':START+timedelta(minutes=1)}]:
            with self.assertRaises(ValueError):self.spool.append(START,bad)
        self.assertIsNone(self.spool.peek())
