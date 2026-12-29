"""Durable, bounded local outbox; MariaDB remains the sole database.

One atomic file per real capture attempt. Only the single SQL writer acknowledges
entries, strictly FIFO, after a confirmed commit (or an explicit missing attempt).
The directory lives in the add-on's persistent /data, never in the image layer.
"""
from collections import deque
from pathlib import Path
from datetime import datetime, timedelta
import json
import os
import tempfile
import threading
from .learning_data import aware, minute_at, MINUTE
from .learning_store import FIELDS

SPOOL_PATH = '/data/hp-outbox-v1'
MAX_PENDING = 14 * 24 * 60  # cap, never evict unacknowledged observations
ACK_RETENTION = timedelta(days=14)  # restore window for a DB backup older than /data

class SpoolFull(RuntimeError):
    pass


def _stamp(minute):
    return aware(minute).strftime('%Y%m%dT%H%MZ')


def _sync_dir(path):
    fd=os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def _atomic_json(path, value):
    # Same filesystem, private mode (mkstemp 0600), no partial final names.
    fd,tmp=tempfile.mkstemp(prefix='.tmp-',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(value,f,allow_nan=False,ensure_ascii=False,separators=(',',':'),
                      default=lambda v:aware(v).isoformat() if isinstance(v,datetime) else _unsupported())
            f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
        _sync_dir(path.parent)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def _unsupported():
    raise TypeError('unsupported outbox value')


def _sample(row, minute):
    if row is None:return None
    if not isinstance(row,dict) or set(row)!=set(FIELDS['samples']):
        raise ValueError('invalid outbox sample columns')
    row=dict(row)
    for key in ('minute_start_utc','captured_at_utc'):
        row[key]=aware(row[key])
    if row['minute_start_utc']!=minute or not minute<=row['captured_at_utc']<minute+MINUTE:
        raise ValueError('outbox sample timestamp mismatch')
    return row


class FileSpool:
    def __init__(self,path=SPOOL_PATH,*,capacity=MAX_PENDING):
        if not isinstance(capacity,int) or capacity<1:raise ValueError('outbox capacity')
        self.path=Path(path);self.capacity=capacity;self.lock=threading.RLock()
        self.path.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.archive=self.path/'acknowledged'
        self.archive.mkdir(mode=0o700,exist_ok=True)
        _sync_dir(self.path.parent)
        self.checkpoint=self.path/'settled.json';self.settled=None;self.broken=False
        if self.checkpoint.exists():
            self.settled=aware(json.loads(self.checkpoint.read_text(encoding='utf-8'))['minute'])
            if self.settled!=minute_at(self.settled):raise ValueError('invalid outbox checkpoint')
        entries=[];seen=set()
        for p in self.path.glob('*.json'):
            if p==self.checkpoint:continue
            stamp,kind=p.stem.split('-')
            minute=aware(datetime.strptime(stamp,'%Y%m%dT%H%MZ'))
            if kind not in ('sample','gap') or minute in seen:raise ValueError('invalid outbox file')
            seen.add(minute)
            if self.settled is not None and minute<=self.settled:
                # Checkpoint can be newer than a restored DB. Preserve payloads
                # for startup reconciliation instead of deleting acknowledged data.
                if kind=='sample':
                    os.replace(p,self.archive/p.name)
                else:
                    p.unlink()
                continue
            entries.append((minute,p,kind=='sample'))
        # Incomplete temporaries were never published; no acknowledged data in them.
        for p in self.path.glob('.tmp-*'):p.unlink()
        _sync_dir(self.path)
        self.pending=deque(sorted(entries));self.sample_count=sum(e[2] for e in entries)
        self._prune_archive()

    def _prune_archive(self):
        files=sorted(self.archive.glob('*-sample.json'))
        if not files:return
        newest=max(aware(datetime.strptime(p.stem[:-7],'%Y%m%dT%H%MZ')) for p in files)
        cutoff=newest-ACK_RETENTION
        changed=False
        for p in files:
            minute=aware(datetime.strptime(p.stem[:-7],'%Y%m%dT%H%MZ'))
            if minute<cutoff:
                p.unlink();changed=True
        if changed:_sync_dir(self.archive)

    def acknowledged_samples(self):
        """Return retained committed payloads for reconciliation after DB restore."""
        with self.lock:
            rows=[]
            for path in sorted(self.archive.glob('*-sample.json')):
                stamp=path.stem[:-7]
                minute=aware(datetime.strptime(stamp,'%Y%m%dT%H%MZ'))
                entry=json.loads(path.read_text(encoding='utf-8'))
                if aware(entry['minute'])!=minute or entry['sample'] is None:
                    raise ValueError('acknowledged outbox record mismatch')
                rows.append((minute,_sample(entry['sample'],minute)))
            return rows

    def last_attempted(self):
        with self.lock:return self.pending[-1][0] if self.pending else self.settled

    def view(self):
        with self.lock:
            return dict(pending_minutes=len(self.pending),pending_samples=self.sample_count,
                        oldest_pending_utc=self.pending[0][0] if self.pending else None,
                        capacity_minutes=self.capacity,settled_minute_utc=self.settled,
                        status='ERROR' if self.broken else 'FULL' if len(self.pending)>=self.capacity else
                        'PENDING' if self.pending else 'EMPTY')

    def append(self,minute,sample):
        minute=aware(minute)
        if minute!=minute_at(minute):raise ValueError('unaligned outbox minute')
        sample=_sample(sample,minute)
        with self.lock:
            if self.broken:raise RuntimeError('outbox storage fault')
            last=self.last_attempted()
            if last is not None and minute<=last:raise ValueError('outbox minute already attempted')
            if len(self.pending)>=self.capacity:raise SpoolFull('outbox full')
            is_sample=sample is not None
            path=self.path/(_stamp(minute)+('-sample.json' if is_sample else '-gap.json'))
            if path.exists():raise ValueError('outbox file already exists')
            try:_atomic_json(path,{'minute':minute.isoformat(),'sample':sample})
            except OSError:
                # If rename/fsync was ambiguous, retain the file and require restart
                # to reconcile disk state. Never publish an uncertain watermark.
                self.broken=True;raise
            self.pending.append((minute,path,is_sample));self.sample_count+=int(is_sample)

    def peek(self):
        with self.lock:
            if self.broken:raise RuntimeError('outbox storage fault')
            if not self.pending:return None
            minute,path,is_sample=self.pending[0]
            entry=json.loads(path.read_text(encoding='utf-8'))
            if aware(entry['minute'])!=minute or (entry['sample'] is not None)!=is_sample:
                raise ValueError('outbox record mismatch')
            return minute,_sample(entry['sample'],minute)

    def acknowledge(self,minute):
        """Only called after the MariaDB transaction returned successfully."""
        with self.lock:
            if self.broken:raise RuntimeError('outbox storage fault')
            if not self.pending or self.pending[0][0]!=minute:raise ValueError('outbox acknowledgment order')
            _,path,is_sample=self.pending[0]
            try:_atomic_json(self.checkpoint,{'minute':minute.isoformat()})
            except OSError:
                self.broken=True;raise
            self.settled=minute;self.pending.popleft();self.sample_count-=int(is_sample)
            # Retain committed payloads so a restored older MariaDB snapshot can
            # be repaired from /data. Gap markers need no DB replay.
            try:
                if is_sample:
                    os.replace(path,self.archive/path.name)
                    _sync_dir(self.path);_sync_dir(self.archive)
                    self._prune_archive()
                else:
                    path.unlink();_sync_dir(self.path)
            except OSError:
                # The durable SQL commit and checkpoint remain authoritative.
                # Startup reconciliation can replay the archive if move completed.
                pass
