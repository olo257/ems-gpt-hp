"""Read-only consumption of the Core-owned UTC quarter temperature contract."""
from datetime import timedelta
from math import isfinite
from .learning_data import aware, quarter_at
from .data import SLOT
from .telemetry import LIMITS

SOURCE="HA_RECORDER_TIME_WEIGHTED_V1"
BRIDGED_SOURCE="HA_RECORDER_5MIN_BRIDGED_V1"
CHANNELS=frozenset(("room","outdoor"))
TABLE="ems_gpt_core_temperature_15"

def activation(value):
    if not value:return None
    from datetime import datetime
    t=datetime.fromisoformat(value.replace("Z","+00:00"))
    if t.tzinfo is None or t.utcoffset() is None:raise ValueError("temperature cutover timezone required")
    t=aware(t)
    if t.minute or t.second or t.microsecond:raise ValueError("temperature cutover must be at a UTC hour")
    return t

def active(start,cutover):
    return cutover is not None and aware(start)>=cutover

def validated(value,key):
    if value is None or isinstance(value,(bool,str,bytes)):return None
    try:v=float(value)
    except (ValueError,TypeError,OverflowError):return None
    lo,hi=LIMITS[key]
    return v if isfinite(v) and lo<=v<=hi else None

def overlay_quarters(rows,canonical,cutover):
    """Precisely scoped join; never change technical values or energy provenance."""
    result=[]
    for original in rows:
        row=dict(original);t=aware(row["slot_start_utc"])
        if active(t,cutover):
            evidence=canonical.get(t,{})
            for k in CHANNELS:
                rec=evidence.get(k)
                row[k]=rec[0] if rec else None
                row[k+"_source"]=rec[2] if rec and len(rec)>2 else SOURCE if rec else None
            outdoor=evidence.get("outdoor")
            row["temperature_available_at_utc"]=outdoor[1] if outdoor else None
        result.append(row)
    return result

def overlay_hours(rows,canonical,cutover):
    result=[]
    for original in rows:
        row=dict(original);t=aware(row["hour_start_utc"])
        if active(t,cutover):
            for k in CHANNELS:
                values=[canonical.get(t+i*SLOT,{}).get(k) for i in range(4)]
                row[k+"_c"]=sum(v[0] for v in values)/4 if all(v is not None for v in values) else None
                row[k+"_source"]=(BRIDGED_SOURCE if any(len(v)>2 and v[2]==BRIDGED_SOURCE for v in values) else SOURCE) if row[k+"_c"] is not None else None
        result.append(row)
    return result
