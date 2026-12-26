"""Offline DBA import of native HA Recorder statistics, never live sample writes.

Input is NDJSON, one {kind:"five"|"hour", k, unit, rows:[[ms,ms,mean],...]}
per entity per chunk. Events JSON is telemetry.py's explicit event history.
No network, secrets, arbitrary SQL identifiers, resampling hourly to quarters,
or interpolation. Historical rows and source are immutable on repeat import.
"""
from __future__ import annotations
from datetime import datetime, timezone, timedelta
from dataclasses import asdict
import argparse
import json
from pathlib import Path
from .telemetry import prepare, UNITS, LIMITS
from .physics import bounded
from .data import scalar
from .learning_data import hour_at, quarter_at

QUARTER_SOURCE="HA_RECORDER_5MIN"
FLAG_BRIDGED_SOURCE="HA_RECORDER_5MIN_FLAG_BRIDGED"
QUARTER_SOURCES=(QUARTER_SOURCE,FLAG_BRIDGED_SOURCE)
HOUR_SOURCE="HA_RECORDER_HOUR"
LIVE_SOURCE="HA_MINUTE_SNAPSHOT"
HOUR_MS=3600000
HOUR_FIELDS={"electric":"co_electric_kwh","outdoor":"outdoor_c",
             "heat":"co_thermal_kwh","outlet":"supply_c","dhw":"dhw_electric_kwh",
             "cool":"cool_electric_kwh","room":"room_c"}
UTC=timezone.utc

def boundary(value,period):
    t=datetime.fromisoformat(value.replace("Z","+00:00")) if isinstance(value,str) else value
    if t.tzinfo is None or t.utcoffset() is None:raise ValueError("explicit UTC offset required")
    t=t.astimezone(UTC)
    if t!=period(t):raise ValueError("unaligned bounds")
    return t

def load_exports(path):
    data={"five":{},"hour":{}}
    with open(path,encoding="utf-8") as f:
        for line in f:
            rec=json.loads(line);kind,k=rec["kind"],rec["k"]
            if kind not in data or k not in UNITS or rec["unit"]!=UNITS[k]:
                raise ValueError("unexpected source/channel/unit")
            obj=data[kind].setdefault(k,{"unit":UNITS[k],"rows":[]})
            obj["rows"].extend(rec["rows"])
    return data

def build_seed(data,events,q_start,q_end,h_start,h_end,*,now=None):
    q_start,q_end=boundary(q_start,quarter_at),boundary(q_end,quarter_at)
    h_start,h_end=boundary(h_start,hour_at),boundary(h_end,hour_at)
    now=now or datetime.now(UTC)
    for a,b in ((q_start,q_end),(h_start,h_end)):
        if not a<b<=now or b-a>timedelta(days=90):raise ValueError("closed bounded history required")
    quarters=[]
    for q in prepare(data["five"],events,q_start,q_end):
        r=asdict(q);r["slot_start_utc"]=r.pop("start")
        if not any(r[k] is not None for k in UNITS):continue
        r.update(source=QUARTER_SOURCE,imported_at_utc=now)
        quarters.append(r)
    hourly={k:{} for k in HOUR_FIELDS}
    for k,obj in data["hour"].items():
        if k not in UNITS or obj["unit"]!=UNITS[k]:raise ValueError("unexpected hour channel/unit")
        seen=set()
        for a,b,value in obj["rows"]:
            if type(a) is not int or type(b) is not int or a%HOUR_MS or b-a!=HOUR_MS or a in seen:
                raise ValueError("duplicate or misaligned hour")
            seen.add(a);v=scalar(value)
            if v is not None:bounded(k,v,*LIMITS[k])
            if k in hourly:hourly[k][a]=v
    hours=[]
    for ts in range(int(h_start.timestamp()*1000),int(h_end.timestamp()*1000),HOUR_MS):
        t=datetime.fromtimestamp(ts/1000,UTC)
        r={field:hourly[k].get(ts) for k,field in HOUR_FIELDS.items()}
        if not any(v is not None for v in r.values()):continue
        # Native Recorder hour rows are archived separately from quarter forecasts.
        # Channel values were validated above; they are never resampled into quarter slots.
        hours.append(dict(hour_start_utc=t,**r,source=HOUR_SOURCE,imported_at_utc=now))
    return quarters,hours

def sql_literal(v):
    if v is None:return "NULL"
    if isinstance(v,datetime):return "'"+v.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")+"'"
    if isinstance(v,(float,int)) and not isinstance(v,bool):
        from math import isfinite
        if not isfinite(v):raise ValueError("invalid numeric")
        return str(v)
    # No user-controlled SQL string literals; only fixed source/mode enums.
    from .telemetry import MODES
    if v in MODES|set(QUARTER_SOURCES)|{HOUR_SOURCE}:return "'"+v+"'"
    raise ValueError("invalid SQL literal")

def write_sql(path,quarters,hours):
    qcols=("slot_start_utc",*UNITS,"signed_water_proxy_kw","mode","source","imported_at_utc")
    hcols=("hour_start_utc",*HOUR_FIELDS.values(),"source","imported_at_utc")
    with open(path,"w",encoding="utf-8") as f:
        f.write("-- Private seed; apply history.sql first. No credentials. UTC keys.\nSTART TRANSACTION;\n")
        for table,cols,rows in (("ems_gpt_hp_history_15",qcols,quarters),
                                ("ems_gpt_hp_history_hourly",hcols,hours)):
            for i in range(0,len(rows),100):
                f.write("INSERT INTO "+table+" ("+",".join("`"+k+"`" for k in cols)+") VALUES\n")
                f.write(",\n".join("("+",".join(sql_literal(r[k]) for k in cols)+")" for r in rows[i:i+100]))
                f.write("\nON DUPLICATE KEY UPDATE "+cols[0]+"="+cols[0]+";\n")
        f.write("COMMIT;\n")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("stats","events","quarter-start","quarter-end","hour-start","hour-end","output"):
        p.add_argument("--"+name,required=True)
    a=p.parse_args()
    q,h=build_seed(load_exports(a.stats),json.loads(Path(a.events).read_text()),a.quarter_start,a.quarter_end,a.hour_start,a.hour_end)
    write_sql(a.output,q,h)
    print(json.dumps({"quarters":len(q),"hours":len(h)}))

if __name__=="__main__":main()
