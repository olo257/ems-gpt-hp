"""Strict offline Recorder 5-minute export -> synchronized quarter summaries.

Input numeric JSON maps name -> {unit, rows:[[start_ms,end_ms,value],...]}.
Input events JSON maps exact channel -> [[epoch_ms,state],...]. Events must
be chronological with a recorded initial state (no backwards fill). Unknown
or transition intervals stay unknown/mixed; never manufacture zeros.
"""
from __future__ import annotations
from dataclasses import dataclass, fields
from datetime import datetime, timezone
from math import isfinite
from statistics import mean
from bisect import bisect_right
from collections import Counter
import csv
import os
import tempfile
from pathlib import Path
from .data import utc_slot, scalar, SLOT
from .physics import bounded

FIVE_MS=300000
QUARTER_MS=900000
UNITS={"outdoor":"°C","inlet":"°C","outlet":"°C","flow":"L/min","freq":"Hz",
       "heat":"kW","electric":"kW","dhw":"kW","cool":"kW","room":"°C",
       "rh":"%","garden":"°C","pv":"W","wind":"km/h"}
EVENT_KEYS=("defrosting_state","threeway_valve_state","twoway_valve_state",
            "internal_heater_state","external_heater_state","force_heater_state")
MODES={"HEAT","IDLE","DHW","DEFROST","MIXED","UNKNOWN","COOL","AUX"}
LIMITS={"outdoor":(-50,55),"inlet":(0,85),"outlet":(0,85),"flow":(0,100),
        "freq":(0,150),"heat":(-20,30),"electric":(0,30),"dhw":(0,30),
        "cool":(0,30),"room":(-5,55),"rh":(0,100),"garden":(-50,55),
        "pv":(0,30000),"wind":(0,150),"signed_water_proxy_kw":(-30,30)}

@dataclass(frozen=True)
class Quarter:
    start: datetime
    outdoor: float|None
    inlet: float|None
    outlet: float|None
    flow: float|None
    freq: float|None
    heat: float|None
    electric: float|None
    dhw: float|None
    cool: float|None
    room: float|None
    rh: float|None
    garden: float|None
    pv: float|None
    wind: float|None
    signed_water_proxy_kw: float|None
    mode: str

    def __post_init__(self):
        object.__setattr__(self,"start",utc_slot(self.start))
        if self.mode not in MODES:
            raise ValueError("unknown mode code")
        for k,(lo,hi) in LIMITS.items():
            val=getattr(self,k)
            if val is not None:
                bounded(k,val,lo,hi)

def numeric_index(raw):
    result={}
    for k,unit in UNITS.items():
        channel=raw.get(k)
        if channel is None:
            result[k]={}; continue
        if channel.get("unit")!=unit:
            raise ValueError(f"{k}: invalid original unit")
        out={}
        for start,end,value in channel["rows"]:
            if (not isinstance(start,int) or isinstance(start,bool) or start%FIVE_MS
                or end-start!=FIVE_MS or start in out):
                raise ValueError(f"{k}: duplicate or nonaligned interval")
            v=scalar(value)
            if v is not None:
                bounded(k,v,*LIMITS[k])
            out[start]=v
        result[k]=out
    return result

def event_index(raw):
    result={}
    for key in EVENT_KEYS:
        seq=raw.get(key,[])
        times=[x[0] for x in seq]
        if any(not isinstance(t,int) or isinstance(t,bool) for t in times) or any(b<=a for a,b in zip(times,times[1:])):
            raise ValueError("event order / duplicate")
        result[key]=(times,[str(x[1]).upper() for x in seq])
    return result

def event_states(index,a,b):
    times,states=index
    i=bisect_right(times,a)-1
    if i<0:
        return {"UNKNOWN"}
    j=bisect_right(times,b-1)
    return set(states[i:j])

def _mode(events,a,b,values,sub):
    states={k:event_states(events[k],a,b) for k in EVENT_KEYS}
    # Explicit defrost takes priority; it is not a COP training interval.
    if "ON" in states["defrosting_state"]:
        return "DEFROST"
    if any("ON" in states[k] for k in EVENT_KEYS[3:]):
        return "AUX"
    allowed=[{"OFF"},{"ROOM","TANK"},{"HEATING","COOLING"},{"OFF"},{"OFF"},{"OFF"}]
    if any(not states[k] or not states[k]<=valid for k,valid in zip(EVENT_KEYS,allowed)):
        return "UNKNOWN"
    if any(len(states[k])!=1 for k in EVENT_KEYS):
        return "MIXED"
    if states["threeway_valve_state"]=={"TANK"}:
        return "DHW"
    if states["twoway_valve_state"]=={"COOLING"}:
        return "COOL"
    if any(values[k] is None for k in ("freq","heat","electric","dhw","cool","flow","inlet","outlet")):
        return "UNKNOWN"
    if values["dhw"]>.01 or values["cool"]>.01:
        return "MIXED"
    if all(v==0 for v in sub["freq"]) and values["heat"]==0:
        return "IDLE"
    if (all(v is not None and v>=10 for v in sub["freq"])
        and all(v is not None and v>=.3 for v in sub["heat"])
        and all(v is not None and v>=.05 for v in sub["electric"])
        and all(v is not None and v>0 for v in sub["flow"])
        and all(o>=i for o,i in zip(sub["outlet"],sub["inlet"]))):
        return "HEAT"
    return "MIXED"

def prepare(raw,raw_events,start,end):
    """Bounds UTC quarters; no upsampling or forward-filling numeric data."""
    a=int(utc_slot(start).timestamp()*1000);b=int(utc_slot(end).timestamp()*1000)
    if a>=b or b-a>366*24*3600000:
        raise ValueError("invalid interval")
    numeric=numeric_index(raw);events=event_index(raw_events);rows=[]
    for t in range(a,b,QUARTER_MS):
        sub={k:[series.get(t+i*FIVE_MS) for i in range(3)] for k,series in numeric.items()}
        v={k:mean(vals) if all(x is not None for x in vals) else None for k,vals in sub.items()}
        mode=_mode(events,t,t+QUARTER_MS,v,sub)
        # Approximate signed water transfer from product of *five-minute means*.
        # Not mean instantaneous product and not a calibrated heat meter.
        valve=event_states(events["threeway_valve_state"],t,t+QUARTER_MS)
        signed=None
        if valve=={"ROOM"} and all(v[k] is not None for k in ("flow","inlet","outlet")):
            signed=mean(.06977*f*(o-i) for f,o,i in zip(sub["flow"],sub["outlet"],sub["inlet"]))
            if not -30<=signed<=30:
                signed=None
        rows.append(Quarter(datetime.fromtimestamp(t/1000,timezone.utc),**v,
                            signed_water_proxy_kw=signed,mode=mode))
    return rows

def write_quarters(path,rows):
    dest=Path(path);name=None
    try:
        with tempfile.NamedTemporaryFile(mode="w",newline="",encoding="utf-8",dir=dest.parent,
                                         delete=False,prefix=".ems-hp-") as f:
            name=f.name
            writer=csv.DictWriter(f,fieldnames=[x.name for x in fields(Quarter)])
            writer.writeheader()
            for r in rows:
                writer.writerow(vars(r))
        os.replace(name,dest)
    finally:
        if name is not None and os.path.exists(name):
            os.unlink(name)

def defrost_events(raw_events,start,end):
    a=int(utc_slot(start).timestamp()*1000);b=int(utc_slot(end).timestamp()*1000)
    if a>=b:
        raise ValueError("invalid interval")
    times,states=event_index(raw_events)["defrosting_state"]
    cuts=[a]+[t for t in times if a<t<b]+[b]
    duration={"ON":0,"OFF":0,"UNKNOWN":0}
    episodes=[]
    for left,right in zip(cuts,cuts[1:]):
        vals=event_states((times,states),left,right)
        state=next(iter(vals)) if len(vals)==1 else "UNKNOWN"
        state=state if state in duration else "UNKNOWN"
        duration[state]+=(right-left)/60000
    for i,(t,state) in enumerate(zip(times,states)):
        if state=="ON" and i+1<len(times) and a<=t<times[i+1]<=b and states[i+1]=="OFF":
            episodes.append((times[i+1]-t)/60000)
    return {"recorded_state_minutes":duration,"complete_on_off_episodes":len(episodes),
            "mean_complete_episode_min":mean(episodes) if episodes else None,
            "min_complete_episode_min":min(episodes) if episodes else None,
            "max_complete_episode_min":max(episodes) if episodes else None,
            "semantics":"RECORDED_FLAG_DURATION_NOT_MEASURED_ENERGY_LOSS"}

def read_quarters(path):
    with open(path,encoding="utf-8-sig",newline="") as f:
        r=csv.DictReader(f)
        required={x.name for x in fields(Quarter)}
        if not r.fieldnames or len(set(r.fieldnames))!=len(r.fieldnames) or not required<=set(r.fieldnames):
            raise ValueError("quarter CSV fields missing or duplicate")
        rows=[Quarter(start=x["start"],mode=x["mode"],**{k:scalar(x[k]) for k in required-{"start","mode"}}) for x in r]
    if not rows or any(b.start-a.start!=SLOT for a,b in zip(rows,rows[1:])):
        raise ValueError("quarter history needs explicit contiguous rows, missing values may be null")
    return rows

def _mode_channel_coverage(rows):
    # These are mode-specific output channels. Raw quarter values remain untouched;
    # expected non-applicable fields do not make a channel incomplete.
    required = {
        "HEAT": {"co": ("electric", "heat")},
        "IDLE": {"co": ("electric", "heat")},
        "DHW": {"dhw": ("electric", "dhw")},
        "DEFROST": {"defrost_electric": ("electric",)},
        "COOL": {"cooling": ("electric", "cool")},
        "AUX": {"auxiliary_electric": ("electric",)},
        "MIXED": {"co": ("electric", "heat"), "dhw": ("electric", "dhw"),
                  "cooling": ("electric", "cool")},
        "UNKNOWN": {},
    }
    by_mode = {}
    counts = Counter(r.mode for r in rows)
    for mode, mode_count in sorted(counts.items()):
        channels = {}
        for channel, fields_required in required[mode].items():
            channel_rows = [r for r in rows if r.mode == mode]
            missing = {name: sum(getattr(r, name) is None for r in channel_rows)
                       for name in fields_required}
            incomplete = sum(any(getattr(r, name) is None for name in fields_required)
                             for r in channel_rows)
            channels[channel] = {
                "required_fields": list(fields_required),
                "complete_quarters": mode_count - incomplete,
                "incomplete_quarters": incomplete,
                "missing_by_field": missing,
            }
        by_mode[mode] = {"quarters": mode_count, "channels": channels}
    return {"by_mode": by_mode, "unclassified_quarters": counts.get("UNKNOWN", 0)}


def quality(rows):
    counts=Counter(r.mode for r in rows)
    # Defrost slots are affected quarter intervals, NOT event duration.
    # Negative proxy is a measured-input approximation only.
    valid=[r for r in rows if r.mode=="DEFROST" and r.signed_water_proxy_kw is not None]
    return {"total_quarters":len(rows),"mode_counts":dict(counts),
            "numeric_complete":{k:sum(getattr(r,k) is not None for r in rows) for k in UNITS},
            "mode_channel_coverage": _mode_channel_coverage(rows),
            "defrost_quarters_with_signed_proxy":len(valid),
            "defrost_missing_signed_proxy_quarters":counts.get("DEFROST",0)-len(valid),
            "defrost_known_negative_net_proxy_kwh":sum(max(0,-r.signed_water_proxy_kw)*.25 for r in valid),
            "defrost_negative_net_proxy_kwh":(sum(max(0,-r.signed_water_proxy_kw)*.25 for r in valid)
                 if counts.get("DEFROST",0)==len(valid) else None),
            "defrost_energy_loss_kwh":None}
