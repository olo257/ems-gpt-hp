"""Reproducible, synthetic-only C (0.5.2) vs C+ (0.5.3) ablation.

Future actual measurements are exclusively scored afterwards. Frequency and
defrost scenarios are measured synthetic history; weather vintages are the
existing synthetic archive. This is intentionally not an installed-HP replay.
"""
from argparse import ArgumentParser
from dataclasses import replace
from math import sin, pi
import json
import platform
from pathlib import Path
from statistics import mean
from time import perf_counter
from ems_gpt_hp.hourly import SLOT, DAY, _metrics
from ems_gpt_hp.weather_research import issue
from ems_gpt_hp.modulation_research import MODEL_KIND, known_frequency
from benchmarks.weather_research import fixture, START

SCENARIOS=("weather_only","persistent_modulation","frequent_defrost",
           "missing_frequency","unknown_defrost","missing_recent_frequency")


def modulated_fixture(name,seed=19,days=40):
    original,archive=fixture(seed,days=days)
    result=[]
    for i,r in enumerate(original):
        q=r.quarter
        # A persistent synthetic thermal-demand regime, observable only through
        # current/past load and frequency. No future measurements are features.
        day=i/96
        factor=1.0 if name=="weather_only" else 1+.26*sin(2*pi*day/8)+.11*sin(2*pi*day/3.5)
        duty=r.defrost_minutes
        if name=="frequent_defrost" and q.outdoor_c<3 and r.humidity_pct>77 and i%9==0:
            duty=12
        # Original fixture explicitly includes 0.4 kW * duty/15. Rebalance
        # this synthetic component, rather than charge defrost twice.
        electric=max(.03,(q.electric_kw-.4*r.defrost_minutes/15)*factor+.4*duty/15)
        heat=max(.1,q.heat_kw*factor)
        hz=min(95.,max(10.,12+11*heat))
        mode="DEFROST" if duty else "HEAT"
        # Confirmed intermittent stopping in mild weather; not an unknown.
        if not duty and q.outdoor_c>5 and i%23<3:
            mode="IDLE";hz=0.;electric=0.;heat=0.
        if name=="missing_frequency":hz=None
        if name=="unknown_defrost":duty=None
        result.append(replace(r,quarter=replace(q,electric_kw=electric,heat_kw=heat),
                              compressor_hz=hz,operating_mode=mode,defrost_minutes=duty))
    return result,archive


def compare(name):
    rows,archive=modulated_fixture(name)
    truth={r.quarter.start:r for r in rows}
    pairs=[];issues=[]
    c_slots=cp_slots=0;freq_pairs=[];duty_pairs=[];prob=[]
    for day in (20,26,32,38):
        origin=START+day*DAY
        # Frequency from the last six hours is missing at decision time;
        # CO and weather remain available. No backfill or future-data leakage.
        inputs=[replace(r,compressor_hz=None) if name=="missing_recent_frequency" and
                origin-24*SLOT<=r.quarter.start<origin else r for r in rows]
        prior={origin-i*DAY:origin-i*DAY for i in range(2,day)}
        t=perf_counter();old=issue(inputs,archive,origin,"synthetic",historic_decisions=prior);old_ms=(perf_counter()-t)*1000
        t=perf_counter();new=issue(inputs,archive,origin,"synthetic",historic_decisions=prior,include_modulation=True);new_ms=(perf_counter()-t)*1000
        # Preserve *every* existing forecast field exactly, including missingness.
        assert all({k:ns[k] for k in os}==os for os,ns in zip(old["steps"],new["steps"]))
        assert all(new[k]==v for k,v in old.items() if k!="steps")
        issues.append(dict(origin=origin.isoformat(),status=new["c_plus_status"],reason=new["c_plus_reason"],
                           c_slots=sum(s["weather_defrost_kwh"] is not None for s in old["steps"]),
                           c_plus_slots=new["c_plus_available_slots"],matched_training=new["c_plus_training_examples"],
                           unique_targets=new["c_plus_unique_training_targets"],issue_days=new["c_plus_training_issue_days"],
                           old_ms=round(old_ms,3),new_ms=round(new_ms,3)))
        for i,s in enumerate(new["steps"]):
            r=truth[origin+i*SLOT];y=r.quarter.electric_kw*.25
            c=s["weather_defrost_kwh"];matched=s.get("c_plus_c_matched_kwh");plus=s.get("c_plus_kwh")
            c_slots+=c is not None;cp_slots+=plus is not None
            if matched is not None and plus is not None:
                assert c is not None
                pairs.append((i,y,c,matched,plus))
            hz=known_frequency(r.operating_mode,r.compressor_hz); phz=s.get("c_plus_expected_frequency_hz")
            if hz is not None and phz is not None:freq_pairs.append((phz,hz))
            d=r.defrost_minutes;p=s.get("c_plus_expected_defrost_probability");m=s.get("c_plus_expected_defrost_minutes")
            if d is not None and p is not None:
                prob.append((p,int(d>0)));duty_pairs.append((m,d))
    archive.close()
    def band(lo,hi):
        common=[r for r in pairs if lo<=r[0]<hi]
        return dict(matched_slots=len(common),original_c=_metrics([(r[2],r[1]) for r in common]),
                    matched_c=_metrics([(r[3],r[1]) for r in common]),c_plus=_metrics([(r[4],r[1]) for r in common]))
    return dict(scenario=name,issues=issues,possible_slots=4*192,original_c_slots=c_slots,c_plus_slots=cp_slots,
                horizons={n:band(l,h) for n,l,h in (("0_6h",0,24),("6_24h",24,96),("24_48h",96,192),("all",0,192))},
                frequency_diagnostic={"slots":len(freq_pairs),"mae_hz":mean(abs(a-b) for a,b in freq_pairs) if freq_pairs else None},
                defrost_diagnostic={"slots":len(prob),"brier":mean((a-b)**2 for a,b in prob) if prob else None,
                                    "minutes_mae":mean(abs(a-b) for a,b in duty_pairs) if duty_pairs else None})


def run():
    reports=[]
    for name in SCENARIOS:
        r=compare(name);reports.append(r)
        all_=r["horizons"]["all"]
        print(name,"C/C+:",r["original_c_slots"],r["c_plus_slots"],"matched MAE:",
              (all_["matched_c"] or {}).get("mae_kwh"),(all_["c_plus"] or {}).get("mae_kwh"),flush=True)
    by={r["scenario"]:r for r in reports}
    for name in ("weather_only","persistent_modulation","frequent_defrost"):
        assert by[name]["c_plus_slots"]>0
    for name in ("missing_frequency","unknown_defrost","missing_recent_frequency"):
        assert by[name]["c_plus_slots"]==0
    for r in reports:
        assert len(r["issues"])==4
        assert r["c_plus_slots"]<=r["original_c_slots"]<=r["possible_slots"]
        assert r["horizons"]["all"]["matched_slots"]==r["c_plus_slots"]
    return dict(data_origin="SYNTHETIC_40D",architecture=platform.machine(),
                model_kind=MODEL_KIND,actuation=False,scenarios=reports,
                scope="RESEARCH_ABLATION_NO_CORE_REPLAY")


if __name__=="__main__":
    p=ArgumentParser();p.add_argument("--output",required=True)
    p.add_argument("--expect-arch",choices=("x86_64","aarch64"))
    args=p.parse_args()
    if args.expect_arch and platform.machine()!=args.expect_arch:raise SystemExit("wrong architecture")
    Path(args.output).write_text(json.dumps(run(),indent=2,allow_nan=False)+"\n")
