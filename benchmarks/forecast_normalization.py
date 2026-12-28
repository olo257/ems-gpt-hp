"""Reproduce the 0.5.1 input mapping vs 0.5.2 on identical synthetic history.
No live weather, HASS, SQL writes, RCE, or claims of real forecast accuracy.
"""
import argparse
import json
import platform
from datetime import timedelta
from pathlib import Path
from time import perf_counter
from ems_gpt_hp.hourly import Quarter, SLOT, DAY, issue as issue_a, _metrics
from ems_gpt_hp.history_seed import LIVE_SOURCE, QUARTER_SOURCE
from ems_gpt_hp.learning_store import reliable_live, reliable_history
from ems_gpt_hp.learning_service import evaluate_quarterly
from ems_gpt_hp.forecast_inputs import select_rows
from ems_gpt_hp.model_shadow import observations
from ems_gpt_hp.weather_research import Observation, issue as issue_bc
from benchmarks.weather_research import fixture, START

SCENARIOS=("live_only","recorder_only","mixed","missing_ancillary","actual_zero",
           "missing_context","conflicting_units","recovery_overlap","late_recorder")
KEYS=("A","B","C")


def raw(r, src):
    q=r.quarter
    row=dict(slot_start_utc=q.start,source=src,outdoor=q.outdoor_c,electric=q.electric_kw,
             heat=q.heat_kw,inlet=q.inlet_c,outlet=q.outlet_c,dhw=q.dhw_kw,cool=q.cool_kw,
             flow=12.,freq=35.,mode="HEAT",rh=r.humidity_pct,signed_water_proxy_kw=r.signed_water_proxy_kw)
    if src==LIVE_SOURCE:
        row.update(sample_count=15,expected_samples=15,updated_at_utc=q.start+SLOT,
                   co_electric_kwh=q.electric_kw*.25,co_thermal_kwh=q.heat_kw*.25,
                   dhw_electric_kwh=0.,cool_electric_kwh=0.,defrost_sample_minutes=r.defrost_minutes)
    else:
        row["imported_at_utc"]=q.start+SLOT
    return row


def legacy_a(rows, origin):
    def power(v):return None if v is None else float(v)*4
    q=[Quarter(r["slot_start_utc"],power(r.get("co_electric_kwh")),r.get("outdoor"),
               power(r.get("co_thermal_kwh")),r.get("inlet"),r.get("outlet"),
               power(r.get("dhw_electric_kwh")),power(r.get("cool_electric_kwh")))
       for r in rows if r["slot_start_utc"]<origin]
    return issue_a(q,origin) if len(q)>=14*96 else {"steps":[],"training_examples":0}


def legacy_observations(rows):
    out=[]
    for r in rows:
        t=r["slot_start_utc"]
        if r["source"]==LIVE_SOURCE and reliable_live(r,"slot_start_utc"):
            stamp=r["updated_at_utc"];e=r["co_electric_kwh"];p=None if e is None else e*4
            duty=r.get("defrost_sample_minutes")
        elif r["source"]==QUARTER_SOURCE and reliable_history(r,"slot_start_utc"):
            stamp=r["imported_at_utc"];p=r["electric"];duty=None
        else:continue
        if stamp is None or p is None or r["outdoor"] is None:continue
        out.append(Observation(Quarter(t,p,r["outdoor"]),max(t+SLOT,stamp)+timedelta(minutes=1),
                               r.get("rh"),duty,r.get("signed_water_proxy_kw")))
    return out


def scenario(name, rows, origin):
    from ems_gpt_hp.learning_store import merge_history
    live=[];seed=[];recovered=[]
    for i,r in enumerate(rows):
        if r.quarter.start>=origin:break
        src=(QUARTER_SOURCE if name in ("recorder_only","late_recorder") or
             name in ("mixed","recovery_overlap") and i%3!=0 else LIVE_SOURCE)
        row=raw(r,src)
        if name=="missing_ancillary":row["heat"]=None;row["co_thermal_kwh"]=None;row["mode"]="UNKNOWN"
        if name=="actual_zero" and i%29==0:row.update(electric=0.,co_electric_kwh=0.)
        if name=="missing_context" and r.quarter.start==origin-SLOT:
            row.update(electric=None,co_electric_kwh=None)
        if name=="conflicting_units" and r.quarter.start==origin-SLOT:row["co_electric_kwh"]=row["electric"]
        if name=="late_recorder":row["imported_at_utc"]=origin
        if name=="recovery_overlap" and src==QUARTER_SOURCE:
            recovered.append(dict(row))
            row["electric"]=None
        (live if src==LIVE_SOURCE else seed).append(row)
    return merge_history(live,seed,"slot_start_utc",recovered),select_rows(live,seed,recovered)


def run():
    rows,archive=fixture(days=24)
    origin=START+21*DAY
    actual={r.quarter.start:r.quarter.electric_kw*.25 for r in rows}
    decision=origin+timedelta(minutes=2)
    decisions={origin-i*DAY:origin-i*DAY+timedelta(minutes=2) for i in range(2,21)}
    outputs=[]
    for name in SCENARIOS:
        before,after=scenario(name,rows,origin)
        versions=[]
        for old,raw_rows in ((True,before),(False,after)):
            at=perf_counter()
            a=legacy_a(raw_rows,origin) if old else evaluate_quarterly(raw_rows,origin,40)
            a_ms=(perf_counter()-at)*1000
            at=perf_counter()
            obs=legacy_observations(raw_rows) if old else observations(raw_rows)
            bc=issue_bc(obs,archive,origin,"synthetic",decision_at=decision,historic_decisions=decisions)
            bc_ms=(perf_counter()-at)*1000
            preds={"A":{s["start_utc"]:s["candidate_kwh"] for s in a["steps"]},
                   "B":{s["start_utc"]:s["weather_kwh"] for s in bc["steps"]},
                   "C":{s["start_utc"]:s["weather_defrost_kwh"] for s in bc["steps"]}}
            versions.append((preds,{"available":{k:sum(v is not None for v in m.values()) for k,m in preds.items()},
                "training":{"A":a["training_examples"],"B":bc["training_examples_b"],"C":bc["training_examples_c"]},
                "a_runtime_ms":round(a_ms,3),"bc_runtime_ms":round(bc_ms,3),"b_reason":bc["reason"],
                "input_quality":a.get("input_quality")}))
        (p,old),(q,new)=versions
        metrics={}
        for k in KEYS:
            matched=[(p[k].get(t.isoformat()),q[k].get(t.isoformat()),actual[t])
                     for t in (origin+i*SLOT for i in range(192))]
            common=[(a,b,y) for a,b,y in matched if a is not None and b is not None]
            metrics[k]={"matched_slots":len(common),
                       "before":_metrics([(a,y) for a,b,y in common]),
                       "after":_metrics([(b,y) for a,b,y in common]),
                       "new_available_mae":_metrics([(b,y) for a,b,y in matched if b is not None]),
                       "max_matched_delta_kwh":max((abs(a-b) for a,b,y in common),default=None)}
        outputs.append({"scenario":name,"before":old,"after":new,"metrics":metrics})
    archive.close()
    by={r["scenario"]:r for r in outputs}
    for r in outputs:
        print(r["scenario"],r["before"]["available"],"->",r["after"]["available"],flush=True)
    assert by["live_only"]["before"]["available"]==by["live_only"]["after"]["available"]
    assert by["live_only"]["after"]["available"]["A"]==by["live_only"]["after"]["available"]["B"]==192
    assert all(by["live_only"]["metrics"][k]["max_matched_delta_kwh"]<1e-10 for k in KEYS)
    assert by["recorder_only"]["before"]["available"]["A"]==0 and by["recorder_only"]["after"]["available"]["A"]==192
    assert by["recorder_only"]["after"]["available"]["C"]==0
    assert by["mixed"]["before"]["available"]["A"]==0 and by["mixed"]["after"]["available"]["A"]==192
    assert by["missing_ancillary"]["before"]["available"]["B"]==0 and by["missing_ancillary"]["after"]["available"]["B"]==192
    assert by["missing_context"]["after"]["available"]["A"]==by["missing_context"]["after"]["available"]["B"]==0
    assert by["conflicting_units"]["after"]["available"]["A"]==by["conflicting_units"]["after"]["available"]["B"]==0
    assert by["actual_zero"]["after"]["input_quality"]["zero_co_slots"]>0
    assert by["late_recorder"]["after"]["available"]["A"]==192 and by["late_recorder"]["after"]["available"]["B"]==0
    return {"architecture":platform.machine(),"data_origin":"SYNTHETIC_24D",
            "scope":"INPUT_NORMALIZATION_ONLY","actuation":False,"scenarios":outputs}

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--output",required=True)
    p.add_argument("--expect-arch",choices=("x86_64","aarch64"))
    args=p.parse_args()
    if args.expect_arch and platform.machine()!=args.expect_arch:raise SystemExit("wrong architecture")
    report=run()
    Path(args.output).write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
