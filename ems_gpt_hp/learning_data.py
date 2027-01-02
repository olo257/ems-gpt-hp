"""Minute snapshots and quality-gated learning aggregates; no device commands."""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
from statistics import mean
from zoneinfo import ZoneInfo
from math import fsum
import json
import re
import urllib.request
from urllib.error import HTTPError
from .physics import bounded
from .data import scalar, SLOT, utc_slot
from .telemetry import Quarter, UNITS, LIMITS, EVENT_KEYS, _mode

MINUTE=timedelta(minutes=1)
HOUR=timedelta(hours=1)
UTC=timezone.utc
HA_STATE_URL="http://supervisor/core/api/template"
MAX_RESPONSE=12*1024*1024
NUMERIC=tuple(UNITS)
FLAGS=EVENT_KEYS
ALLOWED_KEYS=NUMERIC+FLAGS
HP_CHANNELS={"outdoor","inlet","outlet","flow","freq","heat","electric","dhw","cool"}
TEMPERATURE_CHANNELS=frozenset(k for k,unit in UNITS.items() if unit=="°C")
# Explicit semantic channels: percent alone is not evidence of humidity.
HUMIDITY_CHANNELS=frozenset({"rh"})
HELD_CLIMATE_CHANNELS=TEMPERATURE_CHANNELS | HUMIDITY_CHANNELS
ENTITY_PATTERN=re.compile(r"^(sensor|binary_sensor|switch)\.[a-z0-9_]+$")

def aware(value):
    """SQL DATETIME is UTC, unlike Core's local legacy slot keys."""
    if isinstance(value,str):
        value=datetime.fromisoformat(value.replace("Z","+00:00"))
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)

def sqltime(value):
    return aware(value).replace(tzinfo=None)

def minute_at(value):
    return aware(value).replace(second=0,microsecond=0)

def hour_at(value):
    return aware(value).replace(minute=0,second=0,microsecond=0)

def quarter_at(value):
    t=minute_at(value)
    return t.replace(minute=t.minute-t.minute%15)

def day_bounds(day,tz):
    from datetime import date
    if isinstance(day,str):day=date.fromisoformat(day)
    start=datetime.combine(day,datetime.min.time(),tzinfo=tz)
    end=datetime.combine(day+timedelta(days=1),datetime.min.time(),tzinfo=tz)
    return start.astimezone(UTC),end.astimezone(UTC)

def validate_entities(mapping):
    if set(mapping)!=set(ALLOWED_KEYS):
        raise ValueError("all explicit entity mappings required")
    # Outdoor and garden may deliberately share one physical sensor. No
    # other alias is allowed (especially electrical or operating channels).
    distinct = len(set(mapping.values()))
    alias = mapping["outdoor"] == mapping["garden"]
    if distinct != len(mapping) - int(alias):
        raise ValueError("unique entity mappings required except outdoor/garden")
    if any(not isinstance(v,str) or not ENTITY_PATTERN.fullmatch(v) for v in mapping.values()):
        raise ValueError("invalid entity ID, only sensor/binary_sensor/switch read states")
    # Numeric channels must be sensors; allow read-only switch flag only.
    if any(not mapping[k].startswith("sensor.") for k in NUMERIC):
        raise ValueError("numeric entities must be sensors")
    return dict(mapping)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError("HA redirect denied")

def get_states(token,mapping,*,skip=frozenset(),extra_entities=()):
    """Fixed read-only HA template evaluation; never call a service or state-write endpoint.
    Rendering the state object avoids stale serialized last_reported timestamps.
    """
    if not token:
        raise ValueError("Supervisor token missing")
    extra=tuple(extra_entities)
    if len(extra)>16 or any(not isinstance(e,str) or not e.startswith("sensor.") or not ENTITY_PATTERN.fullmatch(e) for e in extra):
        raise ValueError("invalid extra read-only telemetry entities")
    ids=json.dumps(list(dict.fromkeys([v for k,v in validate_entities(mapping).items() if k not in skip]+list(extra))),ensure_ascii=True)
    template=("{% set ns = namespace(rows=[]) %}{% for eid in "+ids+
        " %}{% set s = states[eid] %}{% if s is defined and s is not none %}"
        "{% set ns.rows = ns.rows + [{'entity_id':eid,'state':s.state,"
        "'attributes':{'unit_of_measurement':s.attributes.get('unit_of_measurement'),'friendly_name':s.attributes.get('friendly_name')},"
        "'last_reported':s.last_reported.isoformat(),'last_updated':s.last_updated.isoformat()}] %}"
        "{% endif %}{% endfor %}{{ ns.rows | to_json }}")
    request=urllib.request.Request(HA_STATE_URL,headers={"Authorization":"Bearer "+token,
                          "Accept":"application/json","Content-Type":"application/json"},
                          data=json.dumps({"template":template}).encode("utf-8"),method="POST")
    opener=urllib.request.build_opener(NoRedirect())
    with opener.open(request,timeout=10) as response:
        payload=response.read(MAX_RESPONSE+1)
    if len(payload)>MAX_RESPONSE:
        raise ValueError("HA state response limit")
    states=json.loads(payload)
    if not isinstance(states,list):
        raise ValueError("invalid HA state response")
    return states

def decode_snapshot(states,mapping,captured,*,skip=frozenset()):
    """Filter before persistence; never persist unrelated HA states/attributes."""
    mapping=validate_entities(mapping)
    captured=aware(captured)
    minute=minute_at(captured)
    wanted=set(mapping.values())
    selected={}
    for s in states:
        if isinstance(s,dict) and s.get("entity_id") in wanted:
            if s["entity_id"] in selected:
                raise ValueError("duplicate HA state")
            selected[s["entity_id"]]=s
    row={"minute_start_utc":minute,"captured_at_utc":captured}
    issues={}
    room_report=None
    for key in NUMERIC:
        if key in skip:
            row[key]=None
            continue
        s=selected.get(mapping[key],{})
        reason=None;v=None
        if not s:
            reason="MISSING"
        else:
            attrs=s.get("attributes") or {}
            unit=attrs.get("unit_of_measurement")
            if unit!=UNITS[key]:
                reason="UNIT_MISMATCH"
            else:
                try:
                    v=scalar(s.get("state"))
                    if v is None:
                        raise ValueError("missing")
                    bounded(key,v,*LIMITS[key])
                    stamp=s.get("last_reported") or s.get("last_updated")
                    if not stamp:
                        raise ValueError("timestamp missing")
                    ts=datetime.fromisoformat(stamp.replace("Z","+00:00"))
                    if ts.tzinfo is None:
                        raise ValueError("timestamp without timezone")
                    age=(captured-ts.astimezone(UTC)).total_seconds()
                    # Temperature and relative humidity may remain unchanged for days;
                    # current numeric HA state is valid regardless of report age.
                    # Still reject unavailable, invalid, wrong-unit, future or
                    # absent states. Other channel limits stay unchanged.
                    max_age=None if key in HELD_CLIMATE_CHANNELS else 300 if key in HP_CHANNELS else 3600
                    if key=="room" and age>=-30:
                        room_report={"entity_id":mapping[key],"value_c":v,
                                     "reported_at_utc":ts.astimezone(UTC).isoformat(),
                                     "age_seconds":max(0,age),
                                     "fresh_for_learning":True,
                                     "max_age_seconds":max_age,
                                     "state_evidence":"RECENT_HA_REPORT" if age<60 else "HELD_HA_STATE"}
                    if age < -30 or (max_age is not None and age > max_age):
                        reason="STALE_OR_FUTURE";v=None
                except (ValueError,TypeError,AttributeError):
                    if reason is None: reason="INVALID_OR_UNAVAILABLE"
                    v=None
        if reason:issues[key]=reason
        row[key]=v
    allowed=[{"ON","OFF"},{"ROOM","TANK"},{"HEATING","COOLING"},{"ON","OFF"},{"ON","OFF"},{"ON","OFF"}]
    for key,valid in zip(FLAGS,allowed):
        s=selected.get(mapping[key],{})
        state=str(s.get("state","UNKNOWN")).upper()
        if state not in valid:
            state="UNKNOWN";issues[key]="UNKNOWN_STATE"
        row[key]=state
    row["numeric_present"]=sum(row[k] is not None for k in NUMERIC)
    row["quality_json"]=json.dumps({"source":"HA_TEMPLATE_MINUTE_SNAPSHOT",
                           "flag_evidence":"CURRENT_STATE_AT_POLL_NOT_EVENT_HISTORY",
                           "issues":issues,"room_report":room_report,"deferred_channels":sorted(skip),"numeric_expected":len(NUMERIC)-len(skip)},allow_nan=False)
    return row

def aggregate_slot(rows,start,core_slot_id=None,*,shared=False,temperatures=None):
    """Closed UTC quarter. One observed minute is NOT a full 15-minute average."""
    start=utc_slot(start)
    indexed={}
    for row in rows:
        t=aware(row["minute_start_utc"])
        if t in indexed or not start<=t<start+SLOT or minute_at(t)!=t:
            raise ValueError("duplicate/misaligned sample")
        captured=aware(row["captured_at_utc"])
        if not t<=captured<t+MINUTE:
            raise ValueError("sample capture outside its minute")
        indexed[t]=row
    n=len(indexed)
    complete=n==15 and all(start+i*MINUTE in indexed for i in range(15))
    samples=[indexed[start+i*MINUTE] for i in range(15)] if complete else []
    sub={key:[r.get(key) for r in samples] for key in NUMERIC}
    v={k:mean(values) if complete and all(x is not None for x in values) else None for k,values in sub.items()}
    # Shared temperatures represent a closed quarter, not 15 minute samples.
    if shared:
        for k in ("room","outdoor"):
            v[k]=(temperatures or {}).get(k)
    mode="UNKNOWN";signed=None;defrost=None
    if complete:
        # Construct event-like snapshots only at observed minute boundaries.
        # They do not prove absence of transitions between polls.
        a=int(start.timestamp()*1000);b=a+900000
        events={k:([a+i*60000 for i in range(15)],[r.get(k,"UNKNOWN") for r in samples]) for k in FLAGS}
        mode=_mode(events,a,b,v,sub)
        flag=[r.get("defrosting_state") for r in samples]
        if all(x in {"ON","OFF"} for x in flag):
            defrost=sum(x=="ON" for x in flag)
        if all(r.get("threeway_valve_state")=="ROOM" for r in samples) and all(v[k] is not None for k in ("flow","inlet","outlet")):
            signed=mean(.06977*f*(o-i) for f,o,i in zip(sub["flow"],sub["outlet"],sub["inlet"]))
            if not -30<=signed<=30:signed=None
    quarter=Quarter(start,**v,signed_water_proxy_kw=signed,mode=mode)
    energy={"co_electric_kwh":v["electric"],"co_thermal_kwh":v["heat"],
            "dhw_electric_kwh":v["dhw"],"cool_electric_kwh":v["cool"]}
    return {"slot_start_utc":start,"core_slot_id":core_slot_id,"sample_count":n,
            "expected_samples":15,"quality_status":("COMPLETE_SNAPSHOT" if complete and all(x is not None for k,x in v.items() if not shared or k not in ("room","outdoor"))
                                                   and all(r.get(k) not in (None,"UNKNOWN") for r in samples for k in FLAGS)
                                                   else "PARTIAL" if n else "MISSING"),
            **{k:getattr(quarter,k) for k in NUMERIC},"signed_water_proxy_kw":signed,"mode":mode,
            **{k:x*.25 if x is not None else None for k,x in energy.items()},"defrost_sample_minutes":defrost}

ENERGY_KEYS=("co_electric_kwh","co_thermal_kwh","dhw_electric_kwh","cool_electric_kwh")

def summarize(rows,expected):
    """No extrapolation to missing quarters. Known sums always separate."""
    if expected<=0 or len(rows)>expected:
        raise ValueError("invalid period size")
    times=[aware(r["slot_start_utc"]) for r in rows]
    if len(set(times))!=len(times):
        raise ValueError("duplicate quarter")
    result={"expected_slots":expected,"observed_slots":sum(r["sample_count"]>0 for r in rows),
            "complete_slots":sum(r["quality_status"]=="COMPLETE_SNAPSHOT" for r in rows)}
    full=len(rows)==expected
    for k in ENERGY_KEYS:
        values=[r[k] for r in rows if r[k] is not None]
        result[k]=fsum(values) if full and len(values)==expected else None
        if k in ("co_electric_kwh","co_thermal_kwh"):
            result["known_"+k]=fsum(values)
    q,p=result["co_thermal_kwh"],result["co_electric_kwh"]
    result["cop"]=q/p if q is not None and p is not None and q>=0 and p>0 else None
    for field,key in (("room","room_c"),("outdoor","outdoor_c"),("outlet","supply_c")):
        vals=[r[field] for r in rows if r[field] is not None]
        result[key]=mean(vals) if full and len(vals)==expected else None
    d=[r["defrost_sample_minutes"] for r in rows if r["defrost_sample_minutes"] is not None]
    result["defrost_sample_minutes"]=sum(d) if full and len(d)==expected else None
    return result

def as_quarters(rows, end, days):
    """Explicit missing slots in chronological training input, bounded by history."""
    if not rows:return []
    data={aware(r["slot_start_utc"]):r for r in rows}
    if len(data)!=len(rows):raise ValueError("duplicate quarters")
    start=max(min(data),utc_slot(end)-timedelta(days=days))
    end=utc_slot(end);out=[]
    while start<end:
        r=data.get(start,{})
        out.append(Quarter(start,**{k:r.get(k) for k in NUMERIC},
                           signed_water_proxy_kw=r.get("signed_water_proxy_kw"),
                           mode=r.get("mode","UNKNOWN")))
        start+=SLOT
    return out

