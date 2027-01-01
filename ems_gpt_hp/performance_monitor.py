"""Bounded, read-only process monitoring independent of research/database locks."""
from collections import deque
from pathlib import Path
import ctypes
import logging
import math
import platform
import threading
import time


def read_rss_mib():
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 2)
    except (OSError, ValueError, IndexError):
        pass
    return None


def read_private_mib():
    """USS-like private resident pages; unavailable is not zero."""
    try:
        values = {line.split(":")[0]: int(line.split()[1])
                  for line in Path("/proc/self/smaps_rollup").read_text().splitlines()
                  if line.startswith(("Private_Clean:", "Private_Dirty:"))}
        return round((values["Private_Clean"] + values["Private_Dirty"]) / 1024, 2)
    except (OSError, ValueError, IndexError, KeyError):
        return None


def trim_allocator():
    """Best-effort release of unused glibc heap pages, never live Python objects."""
    try:
        trim = ctypes.CDLL(None).malloc_trim
        trim.argtypes = [ctypes.c_size_t]
        trim.restype = ctypes.c_int
        return bool(trim(0))
    except (AttributeError, OSError):
        return None


def read_system_cpu():
    try:
        values = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
        return sum(values), values[3] + values[4]
    except (OSError, ValueError, IndexError):
        return None


def read_system_ram_pct():
    try:
        values = dict((line.split(":")[0], int(line.split()[1]))
                      for line in Path("/proc/meminfo").read_text().splitlines()
                      if line.startswith(("MemTotal:", "MemAvailable:")))
        return round(100 * (1 - values["MemAvailable"] / values["MemTotal"]), 1)
    except (OSError, ValueError, IndexError, KeyError, ZeroDivisionError):
        return None


class PerformanceMonitor:
    INTERVAL = 5
    RETENTION_HOURS = 48
    MAX_POINTS = 240
    MAX_EVENTS = 512
    PRIVATE_INTERVAL = 30
    TRIM_INTERVAL = 300
    TRIM_MIN_RSS = 96
    TRIM_MIN_GROWTH = 8

    def __init__(self, *, wall=time.time, monotonic=time.monotonic,
                 cpu=time.process_time, rss=read_rss_mib, system_cpu=read_system_cpu,
                 system_ram=read_system_ram_pct, private=read_private_mib, trim=trim_allocator):
        self.backend = {"runtime": platform.python_implementation(), "version": platform.python_version(),
                        "architecture": platform.machine(), "mode": "LEARNING"}
        self.wall, self.monotonic, self.cpu = wall, monotonic, cpu
        self.rss, self.system_cpu, self.system_ram = rss, system_cpu, system_ram
        self.private, self.trim = private, trim
        self._private = None
        self._private_at = None
        self._private_mono = None
        self._events = deque(maxlen=self.MAX_EVENTS)
        self._collectors = {}
        self._collector_active = {}
        self._trimmed_at = None
        self._trim_baseline = None
        self._trim_pending = False
        self._trim_active = False
        self._trim_report = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._samples = deque(maxlen=self.RETENTION_HOURS * 3600 // self.INTERVAL + 1)
        self._previous = None
        self._last_calculation = None
        self._thread = None
        self.started_at = self.wall()
        # One heavyweight research job at a time; FIFO, no collector dependency.
        self._gate = threading.Condition(self._lock)
        self._queue = deque()
        self._active_task = None
        self._tasks = {}

    def sample(self):
        stamp, mono, cpu = self.wall(), self.monotonic(), self.cpu()
        rss, sys_cpu, sys_ram = self.rss(), self.system_cpu(), self.system_ram()
        # Only the sampler calls this expensive procfs read, at most every 30 s.
        if self._private_mono is None or mono-self._private_mono >= self.PRIVATE_INTERVAL:
            private = self.private()
            with self._lock:
                self._private, self._private_at, self._private_mono = private, stamp, mono
        with self._lock:
            if rss is not None and self._trim_baseline is None:
                self._trim_baseline = rss
            percent = system_percent = None
            if self._previous is not None:
                old_mono, old_cpu, old_system = self._previous
                if mono > old_mono and cpu >= old_cpu:
                    percent = round(100 * (cpu - old_cpu) / (mono - old_mono), 2)
                if old_system and sys_cpu:
                    total = sys_cpu[0] - old_system[0]
                    idle = sys_cpu[1] - old_system[1]
                    if total > 0 and 0 <= idle <= total:
                        system_percent = round(100 * (total - idle) / total, 2)
            self._previous = (mono, cpu, sys_cpu)
            self._samples.append((stamp, percent, rss, system_percent, sys_ram))
            if self._active_task is not None and rss is not None:
                old_peak=self._active_task["rss_sampled_peak_mib"]
                self._active_task["rss_sampled_peak_mib"]=rss if old_peak is None else max(old_peak,rss)
            cutoff = stamp - self.RETENTION_HOURS * 3600
            while self._samples and self._samples[0][0] < cutoff:
                self._samples.popleft()

    def start(self):
        if self._thread is not None:
            return
        def loop():
            while not self._stop.is_set():
                try:
                    self.sample()
                    self.maybe_trim()
                except Exception:
                    logging.getLogger(__name__).exception("performance sample failed")
                self._stop.wait(self.INTERVAL)
        self._thread = threading.Thread(target=loop, name="performance-monitor", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)

    def record_calculation(self, kind, duration_s, status):
        with self._lock:
            self._last_calculation = {"kind": kind, "finished_at": self.wall(), "duration_s": round(duration_s, 3),
                               "status": str(status)}

    def run_task(self, kind, function, stop=None):
        """FIFO serialization and process RSS before/after, not per-thread allocation."""
        ticket=object()
        with self._gate:
            self._queue.append((ticket,kind))
            while self._active_task is not None or self._trim_active or self._queue[0][0] is not ticket:
                if stop is not None and stop.is_set():
                    self._queue.remove((ticket,kind));self._gate.notify_all();return None
                self._gate.wait(.25)
            self._queue.popleft()
            if stop is not None and stop.is_set():self._gate.notify_all();return None
            before=self.rss()
            started=self.monotonic()
            self._active_task={"kind":kind,"started_at":self.wall(),"rss_before_mib":before,
                               "rss_sampled_peak_mib":before}
        try:
            result=function()
        except BaseException:
            outcome="ERROR"
            raise
        else:
            outcome="COMPLETE"
            return result
        finally:
            after=self.rss();elapsed=max(0,self.monotonic()-started)
            with self._gate:
                active=self._active_task
                values=[v for v in (before,after,active["rss_sampled_peak_mib"]) if v is not None]
                peak=max(values) if values else None
                change=after-before if before is not None and after is not None else None
                # Ignore idle scheduler ticks; record actual work, errors and RSS movement.
                if elapsed>=.02 or outcome=="ERROR" or (change is not None and abs(change)>=.1):
                    old=self._tasks.get(kind,{})
                    peaks=[v for v in (old.get("max_sampled_peak_mib"),peak) if v is not None]
                    self._tasks[kind]={"runs":old.get("runs",0)+1,"finished_at":self.wall(),
                        "duration_s":round(elapsed,3),"status":outcome,"rss_before_mib":before,
                        "rss_after_mib":after,"rss_delta_mib":round(change,2) if change is not None else None,
                        "rss_sampled_peak_mib":peak,"max_sampled_peak_mib":max(peaks) if peaks else None}
                    self._events.append(dict(kind=kind, scope="RESEARCH", **self._tasks[kind]))
                    if (after is not None and self._trim_baseline is not None and
                            after >= self.TRIM_MIN_RSS and after-self._trim_baseline >= self.TRIM_MIN_GROWTH):
                        self._trim_pending = True
                self._active_task=None
                self._gate.notify_all()

    def observe(self, kind, function, *args, **kwargs):
        """Observe independent workers without entering the research gate."""
        before, started = self.rss(), self.monotonic()
        with self._lock:
            self._collector_active[kind] = self.wall()
        outcome = "COMPLETE"
        try:
            return function(*args, **kwargs)
        except BaseException:
            outcome = "ERROR"
            raise
        finally:
            after, elapsed = self.rss(), max(0, self.monotonic()-started)
            delta = round(after-before, 2) if after is not None and before is not None else None
            with self._lock:
                self._collector_active.pop(kind, None)
                if elapsed >= .02 or outcome == "ERROR" or (delta is not None and abs(delta)>=.1):
                    old = self._collectors.get(kind, {})
                    record = dict(runs=old.get("runs", 0)+1, finished_at=self.wall(),
                                  duration_s=round(elapsed, 3), status=outcome,
                                  rss_before_mib=before, rss_after_mib=after, rss_delta_mib=delta)
                    self._collectors[kind] = record
                    self._events.append(dict(kind=kind, scope="COLLECTOR", **record))

    def observe_task(self, kind, function):
        return lambda *a, **kw: self.observe(kind, function, *a, **kw)

    def maybe_trim(self):
        """Only after substantial growth, with no research active/queued.
        Never acquire collector locks or force a Python garbage collection.
        """
        with self._gate:
            mono = self.monotonic()
            if (not self._trim_pending or self._active_task is not None or self._queue
                    or self._collector_active or self._trim_active or self._stop.is_set()
                    or (self._trimmed_at is not None and mono-self._trimmed_at<self.TRIM_INTERVAL)):
                return
            self._trim_active = True
            self._trim_pending = False
            self._trimmed_at = mono
        before = after = None
        try:
            before = self.rss()
            result = self.trim()
            after = self.rss()
            state = "UNAVAILABLE" if result is None else "RELEASED" if result else "NO_RELEASE"
        except Exception:
            state = "ERROR"
        finally:
            with self._gate:
                self._trim_report = dict(status=state, finished_at=self.wall(),
                    duration_s=round(max(0,self.monotonic()-mono),3),
                    rss_before_mib=before, rss_after_mib=after,
                    rss_delta_mib=round(after-before,2) if before is not None and after is not None else None)
                if after is not None:
                    self._trim_baseline = after
                if state == "UNAVAILABLE":
                    self._trim_pending = False
                self._events.append(dict(kind="ALLOCATOR_TRIM",scope="MAINTENANCE",**self._trim_report))
                self._trim_active = False
                self._gate.notify_all()

    def serial_task(self, kind, function, stop):
        return lambda:self.run_task(kind,function,stop)

    def calculate(self, kind, function):
        """Measure actual HP research work, not idle ticks or Core planner runs."""
        def measured():
            started = self.monotonic()
            try:
                result = function()
            except Exception:
                self.record_calculation(kind, self.monotonic() - started, "ERROR")
                raise
            report = result[0] if isinstance(result, tuple) else result
            self.record_calculation(kind, self.monotonic() - started, report.get("status", "UNKNOWN"))
            return result
        return self.run_task(kind,measured)

    def snapshot(self, hours=1):
        if hours not in (1, 6, 24, 48):
            raise ValueError("invalid performance range")
        now = self.wall()
        cutoff = now - hours * 3600
        with self._lock:
            samples = [s for s in self._samples if cutoff <= s[0] <= now]
            last_calculation = dict(self._last_calculation) if self._last_calculation is not None else None
            tasks = {kind:dict(record) for kind,record in self._tasks.items()}
            active = dict(self._active_task) if self._active_task is not None else None
            waiting = [kind for _,kind in self._queue]
            events = [dict(e) for e in self._events if cutoff <= e["finished_at"] <= now]
            collectors = {kind:dict(record) for kind,record in self._collectors.items()}
            collector_active = dict(self._collector_active)
            private, private_at = self._private, self._private_at
            trim = dict(self._trim_report) if self._trim_report is not None else None
        latest = samples[-1] if samples else None
        # The chart reports peaks of sampled intervals rather than hiding spikes
        # in averages. Fixed time buckets preserve gaps in the sampling history.
        bucket_seconds = max(self.INTERVAL, math.ceil(hours * 3600 / self.MAX_POINTS))
        buckets = {}
        for stamp, cpu, rss, _, _ in samples:
            index = int((stamp - cutoff) // bucket_seconds)
            # If a sample lands exactly at the range end, keep it in the final bucket.
            index = min(index, self.MAX_POINTS - 1)
            bucket = buckets.setdefault(index, [None, None, stamp])
            for i, value in enumerate((cpu, rss)):
                if value is not None:
                    bucket[i] = value if bucket[i] is None else max(bucket[i], value)
            bucket[2] = stamp
        points = [{"timestamp": stamp, "cpu_pct": cpu, "rss_mib": rss}
                  for _, (cpu, rss, stamp) in sorted(buckets.items())]
        return {
            "backend": dict(self.backend),
            "monitor_started_at": self.started_at, "range_hours": hours,
            "from": cutoff, "to": now, "sample_interval_s": self.INTERVAL,
            "bucket_seconds": bucket_seconds, "sample_count": len(samples),
            "first_sample_at": samples[0][0] if samples else None,
            "latest": (dict(zip(("timestamp", "cpu_pct", "rss_mib", "system_cpu_pct",
                                  "system_ram_pct"), latest)) if latest else None),
            "last_calculation": last_calculation, "points": points,
            "research_memory":{"serial_limit":1,"active":active,"waiting":waiting,"tasks":tasks,
                "collectors":collectors,"collector_active":collector_active,"events":events,
                "event_capacity":self.MAX_EVENTS,"private_mib":private,"private_sample_at":private_at,
                "allocator_trim":trim,"trim_min_interval_s":self.TRIM_INTERVAL},
        }
