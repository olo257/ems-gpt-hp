"""Reproducible synthetic 40-day benchmark; no real HASS or RCE data.
Run: python -m benchmarks.weather_research --output report.json
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone, timedelta
from math import sin, cos, pi, exp
import json
from time import perf_counter
import numpy as np
from ems_gpt_hp.hourly import Quarter, SLOT, DAY, issue as baseline, _metrics
from ems_gpt_hp.weather_research import (Observation, Weather, Vintage, WeatherArchive,
                                          issue, defrost_diagnostic)

START=datetime(2026,1,1,tzinfo=timezone.utc)

def fixture(seed=19, days=40, forecast_noise=1.0, gaps=False):
    rng=np.random.default_rng(seed)
    n=(days+4)*96
    t=np.arange(n)/96
    # Fronts, diurnal variation, fog/humidity regimes. Events stochastic;
    # forecast is a noisy independently perturbed meteorological signal.
    temp=1.3+4.1*np.sin(t*.49)+2.3*np.sin(t*.19+2)+1.5*np.sin(2*pi*t-1.6)
    rh=np.clip(76+13*np.sin(t*.68+1)-6*np.sin(2*pi*t-1.6),45,99)
    solar=np.maximum(0,320*np.sin(2*pi*(t%1-.30)))*(1-.005*(rh-50))
    wind=3.0+1.6*np.sin(t*.56)+.6*np.cos(2*pi*t)
    weather=np.column_stack([temp,rh,solar,wind])
    rows=[]
    for i,(a,h,s,w) in enumerate(weather[:days*96]):
        q=max(.25,.195*(21-a)-.0027*s+.08*w)
        supply=31+.14*(3-a)
        cop=np.clip(4.6+.11*a-.05*(supply-31),2.1,6.1)
        probability=.35*exp(-((a+.5)/3.2)**2)*max(0,(h-67)/32)
        d=int(rng.integers(5,16)) if rng.random()<probability else 0
        electric=max(.03,q/cop+.40*d/15+rng.normal(0,.045))
        at=START+i*SLOT
        missing=gaps and i%97==0
        r=Quarter(at,None if missing else electric,float(a),q,supply-4,supply,0,0)
        rows.append(Observation(r,at+SLOT+(2*DAY if gaps and i%113==0 else timedelta()),
                    float(h),None if gaps and i%11==0 else d,(-.7 if d else q)))
    archive=WeatherArchive()
    for i in range(0,days*96,24):
        origin=START+i*SLOT
        # Coarse forecast signal + lead-dependent error, with actual archived
        # issuance and receipt. Synthetic construction only, NOT reforecast API.
        bias=rng.normal(0,forecast_noise)
        rhbias=rng.normal(0,forecast_noise*3)
        forecast=[]
        for j in range(192):
            a,h,s,w=weather[i+j]
            scale=.5+j/192
            forecast.append(Weather(origin+j*SLOT,
                float(a+bias*scale+rng.normal(0,.15*forecast_noise)),
                float(np.clip(h+rhbias*scale,0,100)),
                float(max(0,s*(1+rng.normal(0,.12*forecast_noise)))),
                float(max(0,w+rng.normal(0,.15*forecast_noise)))))
        archive.append(Vintage("synthetic",f"seed{seed}-{i}",origin-timedelta(hours=1),
                         origin-timedelta(minutes=2),tuple(forecast)))
    return rows,archive

def run(seed,noise=1.0,gaps=False):
    rows,archive=fixture(seed,forecast_noise=noise,gaps=gaps)
    values={r.quarter.start:r.quarter.electric_kw for r in rows}
    keys=("A_0.4.12","B_weather","B_matched","C_defrost")
    observations=[]; timings=[]; issues=[]
    # Disjoint 48 h targets; common slots for A/B and B_matched/C.
    for day in range(16,39,4):
        origin=START+day*DAY
        prior=[r.quarter for r in rows if r.available_at<=origin]
        t=perf_counter(); a=baseline(prior,origin); baseline_s=perf_counter()-t
        t=perf_counter(); b=issue(rows,archive,origin,"synthetic"); weather_s=perf_counter()-t
        timings.append({"baseline_s":baseline_s,"weather_s":weather_s})
        issues.append({"origin":origin.isoformat(),"status":b["status"],"reason":b["reason"],
                       "train_b":b["training_examples_b"],"train_c":b["training_examples_c"]})
        for i,(old,new) in enumerate(zip(a["steps"],b["steps"])):
            actual=values.get(origin+i*SLOT)
            actual=None if actual is None else actual*.25
            predictions=(old["candidate_kwh"],new["weather_kwh"],
                         new["weather_matched_kwh"],new["weather_defrost_kwh"])
            observations.append((i,actual,predictions))
    archive.close()
    def compare(indices,lo=0,hi=192):
        relevant=[(actual,p) for i,actual,p in observations if lo<=i<hi and actual is not None]
        common=[(actual,p) for actual,p in relevant if all(p[j] is not None for j in indices)]
        return {"actual_slots":len(relevant),"common_slots":len(common),
                "coverage":len(common)/len(relevant) if relevant else None,
                "metrics":{keys[j]:_metrics([(p[j],actual) for actual,p in common]) for j in indices}}
    return {"seed":seed,"weather_error_scale":noise,"missing_data":gaps,"issues":issues,
            "timings":timings,"ablation_A_B":compare([0,1]),"ablation_Bmatched_C":compare([2,3]),
            "common_all":compare([0,1,2,3]),
            "horizons":{name:compare([0,1],lo,hi) for name,lo,hi in
                        [("0-6h",0,24),("6-24h",24,96),("24-48h",96,192)]},
            "defrost_diagnostic":defrost_diagnostic(rows,START+40*DAY)}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",required=True)
    parser.add_argument("--quick",action="store_true")
    args=parser.parse_args()
    configurations=[(19,1.,False)] if args.quick else [(19,1.,False),(43,2.5,False),(19,1.,True)]
    result={"research_only":True,"actuation":False,"data_source":"SYNTHETIC_40D",
            "baseline":"0.4.12 hourly.issue, unchanged","economic_validation":"NOT_PERFORMED",
            "scenarios":[]}
    for config in configurations:
        result["scenarios"].append(run(*config))
        print("completed",config,flush=True)
        with open(args.output,"w") as file:
            json.dump(result,file,indent=2,allow_nan=False)
if __name__=="__main__":
    main()
