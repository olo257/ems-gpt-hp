"""Synthetic full 7-day archive benchmark (in-memory SQL page double, not live DB)."""
import argparse
import json
from pathlib import Path
import platform
from statistics import median
import threading
import time
import tracemalloc

from ems_gpt_hp.core_settlement_analysis import EXPECTED, window_grid
from test_core_settlement_analysis import START, END, ZONE, FakeStore, archived, evidence


def benchmark():
    e=evidence()
    rows=[archived(e,s) for s in window_grid(START,END)]
    times=[]
    for _ in range(3):
        t=time.perf_counter()
        report=FakeStore(rows).read_window(START,END,ZONE,threading.Event())
        times.append((time.perf_counter()-t)*1000)
        assert report["complete_window"] and report["accepted_slots"]==EXPECTED
        assert abs(report["net_delta_pln"]-EXPECTED*e["net_delta_pln"])<1e-7
    tracemalloc.start()
    try:
        report=FakeStore(rows).read_window(START,END,ZONE,threading.Event())
        _,peak=tracemalloc.get_traced_memory()
    finally:tracemalloc.stop()
    return dict(data="SYNTHETIC_ONLY",scope="CPU_AND_PYTHON_ALLOCATION_WITH_FAKE_DB_NOT_MARIADB",
                architecture=platform.machine(),slots=EXPECTED,evidence_bytes=report["evidence_bytes"],
                median_elapsed_ms=round(median(times),2),max_elapsed_ms=round(max(times),2),
                peak_python_allocation_bytes=peak)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--expect-arch",default=platform.machine())
    p.add_argument("--output",required=True)
    args=p.parse_args()
    if args.expect_arch!=platform.machine():raise SystemExit("Architecture mismatch")
    result=benchmark()
    Path(args.output).write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result))
