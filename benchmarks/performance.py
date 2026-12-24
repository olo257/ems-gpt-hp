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
from test_hourly import synthetic_quarters as synthetic_hp_quarters
from test_hybrid import synthetic_quarters as synthetic_hybrid_quarters
from ems_gpt_hp.hybrid import calibrate, Hybrid, scenario
from ems_gpt_hp.house_pilot import pilot
from ems_gpt_hp.data import SLOT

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
    rows=synthetic_hp_quarters()
    thermal,t=measure(run_demo,3)
    hourly,i=measure(lambda:issue(rows,rows[-1].start),5)
    validation,v=measure(lambda:backtest(rows),3)
    quarters=synthetic_hybrid_quarters()
    hybrid,h=measure(lambda:calibrate(quarters),5)
    fitted=Hybrid.from_dict(h["model_parameters"])
    t0=quarters[-1].start+SLOT
    external=[{"start":t0+i*SLOT,"mode":"HEAT","ambient_c":2,"supply_c":31.5,"heat_kw":3.5} for i in range(192)]
    conditional,c=measure(lambda:scenario(fitted,external),5)
    building,b=measure(lambda:pilot(quarters),5)
    report={"architecture":arch,"platform":platform.platform(),"python":sys.version.split()[0],
            "data_origin":"SYNTHETIC_ONLY","thermal_fit_plus_48h":thermal,
            "quarter_hour_48h":hourly,"quarter_hour_rolling_backtest":validation,
            "hybrid_fit_672_quarters":hybrid,"hybrid_scenario_192_quarters":conditional,
            "house_pilot_672_quarters":building,"hybrid_test_quarters":len(quarters),
            "hybrid_scenario_slots":len(c["steps"]),"hybrid_status":h["status"],
            "quarter_hour_rows":len(rows),"thermal_slots":len(t["forecast"]["steps"]),
            "quarter_hour_slots":len(i["steps"]),"backtest_folds":len(v["folds"]),
            "max_rss_mib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024}
    payload=json.dumps(report,indent=2,allow_nan=False)
    Path(args.output).write_text(payload+"\n")
    print(payload)

if __name__=="__main__":
    main()
