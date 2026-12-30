"""Read-only, bounded research preview and independent operational coverage."""
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from statistics import mean
from .forecast_inputs import inputs, normalize
from .history_seed import LIVE_SOURCE
from .learning_data import quarter_at

Q=timedelta(minutes=15)

def preview(rows, origin, zone):
    origin=quarter_at(origin)
    start=origin-timedelta(days=7)
    groups=defaultdict(lambda: defaultdict(list))
    for n in inputs(rows,origin):
        if n.paired and n.quarter.start>=start:
            t=n.quarter.start.astimezone(zone)
            groups[t.hour,t.minute][t.date()].append(n.quarter.electric_kw/4)
    steps=[]
    for i in range(192):
        stamp=origin+i*Q
        t=stamp.astimezone(zone)
        days=groups[t.hour,t.minute]
        steps.append(dict(slot_start_utc=stamp,candidate_kwh=mean(mean(v) for v in days.values()) if len(days)>=3 else None,sample_days=len(days)))
    def total(items):
        return sum(x["candidate_kwh"] for x in items) if all(x["candidate_kwh"] is not None for x in items) else None
    return dict(research_only=True,actuation=False,origin_utc=origin,steps=steps,valid_slots=sum(s["candidate_kwh"] is not None for s in steps),first_24h_kwh=total(steps[:96]),second_24h_kwh=total(steps[96:]))

def operations(live,seed,recovered,end,zone):
    end=quarter_at(end)
    start=end-timedelta(days=7)
    dhw={}
    duty={}
    for priority,batch in enumerate((live,seed,recovered)):
        for row in batch:
            n=normalize(dict(row,source=LIVE_SOURCE) if priority==0 else row)
            t=n.quarter.start
            if not start<=t<end:continue
            if n.quarter.dhw_kw is not None:
                dhw.setdefault(t,n.quarter.dhw_kw/4)
            if priority==0 and n.defrost_minutes is not None:
                duty.setdefault(t,n.defrost_minutes)
    groups=defaultdict(list)
    for i in range(672):
        t=start+i*Q
        groups[t.astimezone(zone).date()].append(t)
    days=[]
    for day,slots in sorted(groups.items(),reverse=True):
        a=datetime.combine(day,time.min,zone).astimezone(timezone.utc)
        b=datetime.combine(day+timedelta(days=1),time.min,zone).astimezone(timezone.utc)
        d=[dhw[t] for t in slots if t in dhw]
        f=[duty[t] for t in slots if t in duty]
        days.append(dict(local_day=day.isoformat(),expected_slots=len(slots),partial=len(slots)!=int((b-a)/Q),dhw_kwh=sum(d) if d else None,dhw_slots=len(d),defrost_minutes=sum(f) if f else None,defrost_slots=len(f)))
    return dict(research_only=True,actuation=False,start_utc=start,end_utc=end,dhw_slots=len(dhw),defrost_slots=len(duty),days=days)


def execution_days(co_rows, operation_rows, forecast_rows, start, end, zone):
    """Compare archived CO research forecasts and independently metered energy.
    Missing channels stay null; coverage counts complete hourly observations.
    """
    from math import isfinite
    from .learning_data import aware

    start,end=aware(start),aware(end)
    hour=timedelta(hours=1)
    if end-start!=168*hour or any(t.minute or t.second or t.microsecond for t in (start,end)):
        raise ValueError("execution range")
    def index(rows,key):
        return {aware(r[key]):r for r in rows if start<=aware(r[key])<end}
    def value(v,signed=False):
        try:
            n=float(v)
            return n if isfinite(n) and (signed or n>=0) else None
        except (ValueError,TypeError,OverflowError):
            return None
    co=index(co_rows,"hour_start_utc")
    op=index(operation_rows,"hour_start_utc")
    fc=index(forecast_rows,"slot_start_utc")
    groups=defaultdict(list)
    for i in range(168):
        t=start+i*hour
        groups[t.astimezone(zone).date()].append(t)
    def total(values):
        known=[v for v in values if v is not None]
        return (sum(known) if known else None,len(known))
    def predicted(t):
        values=[value(fc.get(t+i*Q,{}).get("candidate_kwh")) for i in range(4)]
        return sum(values) if all(v is not None for v in values) else None
    result={mode:[] for mode in ("co","dhw","cool")}
    for day,slots in sorted(groups.items(),reverse=True):
        a=datetime.combine(day,time.min,zone).astimezone(timezone.utc)
        b=datetime.combine(day+timedelta(days=1),time.min,zone).astimezone(timezone.utc)
        expected=len(slots)
        for mode,source in (("co",co),("dhw",op),("cool",op)):
            ee,ee_hours=total([value(source.get(t,{}).get(mode+"_electric_kwh")) for t in slots])
            thermal,thermal_hours=total([value(source.get(t,{}).get(mode+"_thermal_kwh"),signed=mode=="co") for t in slots])
            forecast,forecast_hours=total([predicted(t) for t in slots]) if mode=="co" else (None,0)
            row=dict(local_day=day.isoformat(),partial=expected!=int((b-a)/hour),expected_hours=expected,
                     forecast_ee=forecast,forecast_ee_hours=forecast_hours,forecast_thermal=None,forecast_thermal_hours=0,
                     forecast_efficiency=None,actual_ee=ee,actual_ee_hours=ee_hours,actual_thermal=thermal,actual_thermal_hours=thermal_hours,
                     actual_efficiency=thermal/ee if ee_hours==thermal_hours==expected and ee>0 and thermal>=0 else None)
            if mode=="co":
                minutes=[value(co.get(t,{}).get("defrost_sample_minutes")) for t in slots]
                row["defrost_minutes"],row["defrost_hours"]=total([v if v is not None and v<=60 else None for v in minutes])
            result[mode].append(row)
    return dict(start_utc=start,end_utc=end,research_only=True,actuation=False,modes=result)


def execution_report(store, operation_power, at, zone):
    """Read each source independently so a missing archive does not hide CO."""
    from .learning_data import hour_at
    end=hour_at(at-Q)
    start=end-timedelta(hours=168)
    sources={}
    def read(name,fn):
        try:
            rows=fn()
            sources[name]="OK"
            return rows
        except Exception:
            sources[name]="UNAVAILABLE"
            return []
    co=read("co",lambda:store.hourly(end,168))
    forecasts=read("forecast",lambda:store.execution_forecast_slots(start,end))
    op=read("operation",lambda:operation_power.report(at,168,zone)["rows"]) if operation_power is not None else []
    if operation_power is None:sources["operation"]="UNAVAILABLE"
    return dict(execution_days(co,op,forecasts,start,end,zone),sources=sources)
