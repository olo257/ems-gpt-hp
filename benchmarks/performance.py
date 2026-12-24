"""Portable, synthetic-only performance workload. No private telemetry in CI."""
import argparse
import json
import platform
import resource
import sys
import time
from pathlib import Path
import statistics
from ems_gpt_hp.demo import run_demo
from ems_gpt_hp.hourly import issue, backtest
from test_hourly import synthetic_hourly

def measure(fn, repetitions):
    durations=[]
    for _ in range(repetitions):
        start=time.perf_counter()
        result=fn()
        durations.append(time.perf_counter()-start)
    return {"runs":repetitions,"median_s":statistics.median(durations),
            "min_s":min(durations),"max_s":max(durations)},result

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",required=True)
    parser.add_argument("--expect-arch", choices=("aarch64","x86_64"))
    args=parser.parse_args()
    arch=platform.machine()
    if args.expect_arch and arch != args.expect_arch:
        raise SystemExit(f"Wrong native architecture: {arch}")
    rows=synthetic_hourly()
    thermal,t=measure(run_demo,3)
    hourly,i=measure(lambda:issue(rows,rows[-1].start),5)
    validation,v=measure(lambda:backtest(rows),3)
    report={"architecture":arch,"platform":platform.platform(),"python":sys.version.split()[0],
            "data_origin":"SYNTHETIC_ONLY","thermal_fit_plus_48h":thermal,
            "hourly_48h":hourly,"hourly_rolling_backtest":validation,
            "hourly_rows":len(rows),"thermal_slots":len(t["forecast"]["steps"]),
            "hourly_slots":len(i["steps"]),"backtest_folds":len(v["folds"]),
            "max_rss_mib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024}
    payload=json.dumps(report,indent=2,allow_nan=False)
    Path(args.output).write_text(payload+"\n")
    print(payload)

if __name__=="__main__":
    main()
