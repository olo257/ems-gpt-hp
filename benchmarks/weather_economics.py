"""Independent synthetic 48h perfect-other-input battery LP/replay.

Not EMS-GPT Core: no PPD, DHW/EV, rolling replans, demand constraints or
production RCE. Uses 15 kWh / 5 kW and an illustrative buy markup +0.59 PLN.
Requires scipy for this benchmark only. No HA access.
"""
from __future__ import annotations
import argparse
import json
from math import pi
import numpy as np
from scipy.optimize import linprog
from .weather_research import fixture, START, DAY, SLOT
from ems_gpt_hp.hourly import issue as baseline
from ems_gpt_hp.weather_research import issue as weather_issue

CAP=15.
LIMIT=5.*.25
EFF=.95
FLOOR=.15*CAP
START_SOC=.5*CAP

def plan(load,pv,rce):
    n=len(load)
    # charge, discharge, import, export, curtailed PV, stored energy
    buy=np.asarray(rce)+.59
    rce=np.asarray(rce)
    positive=rce>0
    c=np.concatenate([np.full(n,1e-5),np.full(n,1e-5),buy,
                      -np.maximum(0,rce),np.zeros(2*n)])
    a=np.zeros((2*n+1,6*n)); b=np.zeros(2*n+1)
    for i in range(n):
        a[i,[i,n+i,2*n+i,3*n+i,4*n+i]]=[-1,1,1,-1,-1]
        b[i]=load[i]-pv[i]
        a[n+i,[i,n+i,5*n+i]]=[-EFF,1/EFF,1]
        if i: a[n+i,5*n+i-1]=-1
        else: b[n+i]=START_SOC
    a[-1,-1]=1; b[-1]=START_SOC
    bounds=([(0,LIMIT)]*(2*n)+[(0,None)]*n+
            [(0,None) if p else (0,0) for p in positive]+
            [(0,float(v)) for v in pv]+[(FLOOR,CAP)]*n)
    res=linprog(c,A_eq=a,b_eq=b,bounds=bounds,method="highs")
    if not res.success: raise RuntimeError(res.message)
    ch,dis=res.x[:n],res.x[n:2*n]
    if np.max(np.minimum(ch,dis))>1e-6:
        raise ValueError("simultaneous charge/discharge")
    return ch,dis,res.x[5*n:]

def replay(actual,pv,rce,schedule):
    ch,dis,soc=schedule
    grid=actual-pv+ch-dis
    imp=np.maximum(0,grid)
    exp=np.where(rce>0,np.maximum(0,-grid),0)
    cost=float(imp@(rce+.59)-exp@np.maximum(0,rce))
    return {"cost_pln":cost,"import_kwh":float(imp.sum()),"export_kwh":float(exp.sum()),
            "end_soc_pct":float(soc[-1]/CAP*100),"min_soc_pct":float(soc.min()/CAP*100),
            "max_soc_pct":float(soc.max()/CAP*100)}

def run(seed,noise):
    data,archive=fixture(seed,forecast_noise=noise)
    actual_by_time={r.quarter.start:r.quarter.electric_kw for r in data}
    reports=[]
    for day in range(16,39,4):
        origin=START+day*DAY
        a=baseline([r.quarter for r in data if r.available_at<=origin],origin)
        b=weather_issue(data,archive,origin,"synthetic")
        forecasts={"A_0.4.12":[s["candidate_kwh"] for s in a["steps"]],
                   "B_weather":[s["weather_kwh"] for s in b["steps"]]}
        actual=np.array([actual_by_time[origin+i*SLOT]*.25 for i in range(192)])
        if any(v is None for seq in forecasts.values() for v in seq): continue
        t=np.arange(192)/4
        hour=t%24
        # Identical known non-HP inputs for A/B/oracle; illustrative, not
        # the user's actual tariff, PV, or house demand.
        base=(.42+.45*((hour>=17)&(hour<=21))+.32*((hour>=6)&(hour<8)))*.25
        pv=np.maximum(0,2.4*np.sin(2*pi*(hour-8)/18))*((hour>=8)&(hour<=16))*.25
        rce=.07+.30*((hour>=6)&(hour<9))+.63*((hour>=17)&(hour<21))-.13*((hour>=11)&(hour<14))
        forecasts["oracle_actual_HP"]=actual
        costs={}
        for name,f in forecasts.items():
            dispatch=plan(np.asarray(f)+base,pv,rce)
            costs[name]=replay(actual+base,pv,rce,dispatch)
        reports.append({"origin":origin.isoformat(),"metrics":costs})
    archive.close()
    return {"seed":seed,"weather_error_scale":noise,"windows":reports,
            "sum_cost_pln":{name:sum(x["metrics"][name]["cost_pln"] for x in reports)
                            for name in ("A_0.4.12","B_weather","oracle_actual_HP")}}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",required=True)
    args=parser.parse_args()
    result={"scope":"SYNTHETIC_LP_NOT_EMS_GPT_CORE","data_source":"SYNTHETIC_40D",
            "actuation":False,"capacity_kwh":CAP,"power_kw":LIMIT/.25,
            "charge_discharge_efficiency_each":EFF,"floor_pct":15,"terminal_soc_pct":50,
            "other_inputs_perfectly_known":True,"rce_is_synthetic":True,
            "cases":[run(19,1.),run(43,2.5)]}
    with open(args.output,"w") as f: json.dump(result,f,indent=2,allow_nan=False)
if __name__=="__main__": main()
