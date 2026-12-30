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
