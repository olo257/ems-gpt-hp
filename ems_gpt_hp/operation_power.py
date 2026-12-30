"""Independent read-only CWU/cooling power reporting from HA Recorder.
Does not alter existing training, settlement or database schemas.
"""
from datetime import datetime, timedelta, timezone
from math import isfinite
from threading import Lock

UTC=timezone.utc
HOUR=timedelta(hours=1)
STATS="http://supervisor/core/api/services/recorder/get_statistics?return_response"
CHANNELS={
    "dhw_electric_kwh":"sensor.panasonic_heat_pump_main_dhw_power_consumption",
    "dhw_thermal_kwh":"sensor.panasonic_heat_pump_main_dhw_power_production",
    "cool_electric_kwh":"sensor.panasonic_heat_pump_main_cool_power_consumption",
    "cool_thermal_kwh":"sensor.panasonic_heat_pump_main_cool_power_production",
}

def numeric(value):
    if isinstance(value,bool):return None
    try:v=float(value)
    except (ValueError,TypeError,OverflowError):return None
    return v if isfinite(v) and v>=0 else None

def stamp(value):
    t=datetime.fromisoformat(value.replace("Z","+00:00"))
    if t.tzinfo is None:raise ValueError("timezone required")
    return t.astimezone(UTC)

def hourly_rows(stats,start,end):
    """Hourly time-weighted mean kW × one hour = kWh; missing stays null."""
    rows={start+i*HOUR:{"hour_start_utc":start+i*HOUR,**dict.fromkeys(CHANNELS)}
          for i in range(int((end-start)/HOUR))}
    if not isinstance(stats,dict) or not set(stats)<=set(CHANNELS.values()):
        raise ValueError("unexpected statistics")
    for key,eid in CHANNELS.items():
        seen=set()
        for rec in stats.get(eid,[]):
            a,b=stamp(rec["start"]),stamp(rec["end"])
            if a not in rows or b-a!=HOUR or a in seen:raise ValueError("invalid hourly interval")
            seen.add(a)
            rows[a][key]=numeric(rec.get("mean"))
    return list(rows.values())

def daily_rows(rows,zone):
    by_day={}
    for row in rows:
        day=row["hour_start_utc"].astimezone(zone).date()
        by_day.setdefault(day,[]).append(row)
    result=[]
    for day,items in sorted(by_day.items(),reverse=True):
        a=datetime.combine(day,datetime.min.time(),zone).astimezone(UTC)
        b=datetime.combine(day+timedelta(days=1),datetime.min.time(),zone).astimezone(UTC)
        expected=len(items)
        r={"local_day":day.isoformat(),"expected_hours":expected,"partial":expected!=int((b-a)/HOUR)}
        for key in CHANNELS:
            vals=[x[key] for x in items if x[key] is not None]
            r[key]=sum(vals) if vals else None
            r[key+"_hours"]=len(vals)
        for mode,metric in (("dhw","cop"),("cool","eer")):
            e,t=mode+"_electric_kwh",mode+"_thermal_kwh"
            r[metric]=r[t]/r[e] if r[e+"_hours"]==r[t+"_hours"]==expected and r[e]>0 else None
        result.append(r)
    return result

class OperationPower:
    def __init__(self,token,mapping,*,request=None,state_reader=None):
        # Runtime imports preserve pure tests without HA dependencies.
        if request is None:
            from .recorder_recovery import request_json
            request=request_json
        if state_reader is None:
            from .learning_data import get_states
            state_reader=get_states
        self.request,self.state_reader,self.token=request,state_reader,token
        self.mapping=dict(mapping,dhw=CHANNELS["dhw_electric_kwh"],cool=CHANNELS["cool_electric_kwh"],
                          heat=CHANNELS["dhw_thermal_kwh"],electric=CHANNELS["cool_thermal_kwh"])
        self.cache={};self.lock=Lock()
        self.current_at=None;self.current={}

    def report(self,at,hours,zone):
        if hours not in (24,48,168,720):raise ValueError("range")
        end=(at-timedelta(minutes=15)).astimezone(UTC).replace(minute=0,second=0,microsecond=0)
        start=end-hours*HOUR
        with self.lock:
            if self.current_at is None or at-self.current_at>=timedelta(minutes=1):
                self.current={}
                try:
                    states=self.state_reader(self.token,self.mapping)
                    by_id={s["entity_id"]:s for s in states}
                    for key,eid in CHANNELS.items():
                        s=by_id.get(eid,{})
                        if s.get("attributes",{}).get("unit_of_measurement")=="kW":
                            self.current[key]=numeric(s.get("state"))
                except Exception:
                    pass
                self.current_at=at
            cached=self.cache.get(hours)
            if cached is None or cached[0]!=end or at-cached[1]>=timedelta(minutes=5):
                # Query only expected entities with explicit kW conversion.
                # This service returns data; it does not mutate Recorder.
                response=self.request(self.token,STATS,dict(start_time=start.isoformat(),end_time=end.isoformat(),
                    statistic_ids=list(CHANNELS.values()),period="hour",types=["mean"],units={"power":"kW"}))
                stats=response["service_response"]["statistics"]
                rows=hourly_rows(stats,start,end)
                self.cache[hours]=(end,at,rows)
            else:rows=cached[2]
            return dict(source="HA_RECORDER_HOURLY_MEAN",start_utc=start,end_utc=end,
                        current=dict(self.current),current_checked_utc=self.current_at,
                        rows=rows,days=daily_rows(rows,zone),research_only=True,actuation=False)
