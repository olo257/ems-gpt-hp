"""Independent read-only CWU/cooling power reporting from HA Recorder.
Uses an independent append-only archive; no changes to training or settlement.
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
    def __init__(self,token,mapping,*,request=None,state_reader=None,archive=None):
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
        self.cache={};self.lock=Lock();self.archive=archive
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
            source="HA_RECORDER_HOURLY_MEAN"
            if self.archive is not None:
                rows=self.archive.hourly(start,end)
                source="MARIADB_RECORDER_ARCHIVE"
            else:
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
            return dict(source=source,start_utc=start,end_utc=end,
                        current=dict(self.current),current_checked_utc=self.current_at,
                        rows=rows,days=daily_rows(rows,zone),research_only=True,actuation=False)

TABLE="ems_gpt_hp_operation_energy"
Q=timedelta(minutes=15)
FIVE=timedelta(minutes=5)
SOURCES={15:"HA_RECORDER_5MIN_MEAN_V1",60:"HA_RECORDER_HOUR_MEAN_V1"}

def archive_rows(stats,start,end,minutes):
    """Emit channel-independent rows; a quarter needs all three 5-minute means."""
    if minutes not in (15,60):raise ValueError("period")
    if not isinstance(stats,dict) or not set(stats)<=set(CHANNELS.values()):
        raise ValueError("unexpected statistics")
    interval=FIVE if minutes==15 else HOUR
    period=timedelta(minutes=minutes)
    if start>=end or (end-start)%period or start.minute%minutes or start.second or start.microsecond:
        raise ValueError("unaligned period")
    out=[]
    for eid,records in stats.items():
        seen={}
        for rec in records:
            a,b=stamp(rec["start"]),stamp(rec["end"])
            if not start<=a<b<=end or b-a!=interval or a.minute%int(interval.total_seconds()/60) or a.second or a.microsecond or a in seen:
                raise ValueError("invalid stats interval")
            seen[a]=numeric(rec.get("mean"))
        for i in range(int((end-start)/period)):
            t=start+i*period
            values=[seen.get(t+j*interval) for j in range(int(period/interval))]
            if all(v is not None for v in values):
                out.append((eid,minutes,t,sum(values)*interval.total_seconds()/3600,SOURCES[minutes]))
    return out

def sqltime(t):
    return t.astimezone(UTC).replace(tzinfo=None)

class OperationArchive:
    """Fixed additive relation, SELECT plus INSERT only."""
    def __init__(self,connection):
        self.connection=connection
    def read(self,start,end,minutes):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT entity_id,period_start_utc,energy_kwh,source FROM "+TABLE+
                " WHERE period_minutes=%s AND period_start_utc >=%s AND period_start_utc <%s"+
                " AND entity_id IN (%s,%s,%s,%s)",(minutes,sqltime(start),sqltime(end),*CHANNELS.values()))
            rows=cur.fetchall()
        out={}
        for r in rows:
            t=r["period_start_utc"].replace(tzinfo=UTC)
            v=numeric(r["energy_kwh"])
            if v is not None and r["source"]==SOURCES[minutes]:
                out[(r["entity_id"],t)]=v
        return out
    def store(self,rows,existing,at):
        inserted=0
        with self.connection() as conn,conn.cursor() as cur:
            for eid,minutes,t,v,source in rows:
                if (eid,t) in existing:continue
                try:
                    cur.execute("INSERT INTO "+TABLE+" (entity_id,period_minutes,period_start_utc,energy_kwh,source,recorded_at_utc)"+
                                " VALUES (%s,%s,%s,%s,%s,%s)",(eid,minutes,sqltime(t),v,source,sqltime(at)))
                    inserted+=cur.rowcount
                except Exception as exc:
                    # Only duplicate-key races are benign; never ignore other SQL errors.
                    if not exc.args or exc.args[0]!=1062:raise
        return inserted
    def hourly(self,start,end):
        existing=self.read(start,end,60)
        return [{"hour_start_utc":t,**{key:existing.get((eid,t)) for key,eid in CHANNELS.items()}}
                for t in (start+i*HOUR for i in range(int((end-start)/HOUR)))]

class OperationRecovery:
    """Recent window first, then bounded round-robin backfill independent of CO."""
    def __init__(self,archive,request,token,history_days,status,stop,clock):
        self.archive,self.request,self.token=archive,request,token
        self.days=max(30,min(90,history_days))
        self.status,self.stop,self.clock=status,stop,clock
        self.cursor={15:0,60:0}
        self.inserted={15:0,60:0}
    def window(self,start,end,minutes,at):
        existing=self.archive.read(start,end,minutes)
        expected=len(CHANNELS)*int((end-start)/timedelta(minutes=minutes))
        if len(existing)==expected:return 0
        response=self.request(self.token,STATS,dict(start_time=start.isoformat(),end_time=end.isoformat(),
            statistic_ids=list(CHANNELS.values()),period="5minute" if minutes==15 else "hour",
            types=["mean"],units={"power":"kW"}))
        rows=archive_rows(response["service_response"]["statistics"],start,end,minutes)
        return self.archive.store(rows,existing,at)
    def tick(self):
        at=self.clock()
        end=(at-timedelta(minutes=15)).astimezone(UTC).replace(minute=0,second=0,microsecond=0)
        try:
            for minutes,days in ((15,7),(60,self.days)):
                # Latest hour every tick; older 24h windows rotate without starvation.
                recent=end
                if minutes==15:
                    t=(at-timedelta(minutes=15)).astimezone(UTC)
                    recent=t.replace(minute=t.minute//15*15,second=0,microsecond=0)
                self.inserted[minutes]+=self.window(recent-HOUR,recent,minutes,at)
                for _ in range(3):
                    if self.stop.is_set():return
                    i=self.cursor[minutes]%days
                    self.cursor[minutes]=(i+1)%days
                    b=end-timedelta(days=i)
                    self.inserted[minutes]+=self.window(b-timedelta(days=1),b,minutes,at)
            self.status.update(operation_recovery=dict(state="IDLE",checked_at_utc=at,
                inserted_quarters=self.inserted[15],inserted_hours=self.inserted[60],
                quarter_days=7,hour_days=self.days))
        except Exception as e:
            code=e.args[0] if e.args else None
            self.status.update(operation_recovery=dict(state="WAITING_SCHEMA" if code in (1044,1142,1146) else "RETRYING",
                checked_at_utc=at,inserted_quarters=self.inserted[15],inserted_hours=self.inserted[60]))
    def loop(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(60)
