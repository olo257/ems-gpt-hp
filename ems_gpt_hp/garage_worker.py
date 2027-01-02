"""Append-only garage climate collection and offline legacy compatibility."""
from dataclasses import dataclass
from .thermal_calibration import retry_probe_due, retry_data_ready, usable_input_stamps
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite, ceil
from statistics import mean
from .learning_data import ENTITY_PATTERN, aware, quarter_at, sqltime, get_states
from .recorder_recovery import STATS, stamp, request_json
from .thermal_calibration import TWO_ZONE_CONTRACT
from .thermal_radiation import GRACE as RADIATION_GRACE, site_key
from .garage_thermal import evaluate_two_zone, AREAS
from .thermal_reference import REFERENCE_FROM, reference_metadata, evaluate_reference, reference_preview, PREVIEW_LOOKBACK
from .thermal_calibration import REFERENCE_V2_CONTRACT
from .weather_shadow import dump, now

TABLE="ems_gpt_hp_garage_climate_15"
SOURCE="HA_RECORDER_5MIN_X3_V1"
Q=timedelta(minutes=15)
GRACE=timedelta(minutes=5)
# A small phase offset lets Recorder publish the final native statistic.
CHECK_OFFSET=timedelta(seconds=10)
RECOVERY=timedelta(days=7)
CHANNELS={"temperature":("°C",-30,55),"humidity":("%",0,100)}


def next_garage_check(at):
    """First quarter boundary + Recorder grace + offset strictly after at."""
    at=aware(at)
    phase=GRACE+CHECK_OFFSET
    return quarter_at(at-phase)+Q+phase


@dataclass(frozen=True)
class GarageSettings:
    enabled:bool=False
    temperature_entity:str=""
    humidity_entity:str=""
    from_utc:datetime|None=None

    def __post_init__(self):
        if type(self.enabled) is not bool:raise ValueError("garage enabled flag")
        if self.enabled:
            if (not all(isinstance(e,str) and e.startswith("sensor.") and ENTITY_PATTERN.fullmatch(e)
                        for e in (self.temperature_entity,self.humidity_entity))
                or self.temperature_entity==self.humidity_entity):
                raise ValueError("distinct garage sensors required")
            t=self.from_utc
            if t is None or t.tzinfo is None or t.utcoffset() is None or aware(t)!=quarter_at(t):
                raise ValueError("explicit quarter-aligned garage activation required")
            object.__setattr__(self,"from_utc",aware(t))

    @classmethod
    def load(cls,raw):
        stamp=raw.get("thermal_garage_from_utc","")
        t=datetime.fromisoformat(stamp.replace("Z","+00:00")) if stamp else None
        return cls(raw.get("thermal_garage_enabled",False),raw.get("thermal_garage_temperature_entity",""),
                   raw.get("thermal_garage_humidity_entity",""),t)

    @property
    def entities(self):return {"temperature":self.temperature_entity,"humidity":self.humidity_entity}

    @property
    def scope(self):
        if not self.enabled:raise ValueError("garage disabled")
        return sha256(dump([SOURCE,self.entities,self.from_utc.isoformat()]).encode()).hexdigest()


def valid(v,channel):
    _,lo,hi=CHANNELS[channel]
    return v is not None and not isinstance(v,(bool,str,bytes)) and isfinite(v) and lo<=v<=hi


def means(payload,settings,start,end,valid_channels):
    """Three exact native five-minute averages per channel, no fill."""
    data=payload["service_response"]["statistics"]
    if not isinstance(data,dict) or not set(data)<={eid for k,eid in settings.entities.items() if k in valid_channels}:raise ValueError("garage response scope")
    lo=int(start.timestamp()*1000);hi=int(end.timestamp()*1000);out=[]
    for channel,eid in settings.entities.items():
        if channel not in valid_channels:continue
        bins={}
        for r in data.get(eid,[]):
            a,b=stamp(r["start"]),stamp(r["end"])
            if a%300000 or b-a!=300000 or not lo<=a<b<=hi or a in bins:
                raise ValueError("bad garage statistics grid")
            v=r.get("mean")
            bins[a]=float(v) if valid(v,channel) else None
        t=start
        while t<end:
            a=int(t.timestamp()*1000);vals=[bins.get(a+i*300000) for i in range(3)]
            if all(v is not None for v in vals):out.append((t,channel,mean(vals)))
            t+=Q
    return out


class GarageReader:
    def __init__(self,token,mapping,settings,*,request=request_json,state_reader=get_states):
        self.token,self.mapping,self.settings=token,mapping,settings
        self.request,self.state_reader=request,state_reader

    def units(self):
        states=self.state_reader(self.token,self.mapping,extra_entities=tuple(self.settings.entities.values()))
        seen={}
        for row in states:
            eid=row["entity_id"]
            if eid in seen:raise ValueError("duplicate garage state")
            seen[eid]=row.get("attributes",{}).get("unit_of_measurement")
        return {k for k,eid in self.settings.entities.items() if seen.get(eid)==CHANNELS[k][0]}

    def read(self,start,end,channels):
        if start<self.settings.from_utc or start!=quarter_at(start) or end!=quarter_at(end) or not timedelta(0)<end-start<=timedelta(hours=1):
            raise ValueError("garage statistics bounds")
        if not channels:return []
        data=self.request(self.token,STATS,dict(start_time=start.isoformat(),end_time=end.isoformat(),
                    statistic_ids=[eid for k,eid in self.settings.entities.items() if k in channels],period="5minute",types=["mean"]))
        return means(data,self.settings,start,end,channels)


class GarageStore:
    def __init__(self,connection,settings):self.connection,self.settings=connection,settings

    def read(self,start,end,*,recorded=None):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"SELECT slot_start_utc,channel,entity_id,value_num,recorded_at_utc FROM {TABLE} WHERE scope_id=%s AND slot_start_utc>=%s AND slot_start_utc<%s ORDER BY slot_start_utc,channel",
                (self.settings.scope,sqltime(max(start,self.settings.from_utc)),sqltime(end)))
            out={}
            for r in cur.fetchall():
                channel=r["channel"];t=aware(r["slot_start_utc"])
                if channel not in CHANNELS or r["entity_id"]!=self.settings.entities[channel] or not valid(r["value_num"],channel) or not max(start,self.settings.from_utc)<=t<end or t!=quarter_at(t):raise ValueError("garage row contract")
                out.setdefault(t,{})[channel]=float(r["value_num"])
                if recorded is not None and r.get("recorded_at_utc") is not None:
                    recorded[(t,channel)]=aware(r["recorded_at_utc"])
            return out

    def append(self,rows,received):
        import pymysql
        count=0
        with self.connection() as conn,conn.cursor() as cur:
            for t,channel,value in rows:
                if channel not in CHANNELS or not valid(value,channel) or t<self.settings.from_utc or t!=quarter_at(t) or t+Q>received:
                    raise ValueError("invalid garage archive row")
                try:cur.execute(f"INSERT INTO {TABLE} (scope_id,slot_start_utc,channel,entity_id,value_num,recorded_at_utc,source) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (self.settings.scope,sqltime(t),channel,self.settings.entities[channel],value,sqltime(received),SOURCE))
                except pymysql.err.IntegrityError as e:
                    if not e.args or e.args[0]!=1062:raise
                else:count+=cur.rowcount
        return count


class GarageClimateWorker:
    def __init__(self,opts,archive,reader,history,thermal,status,stop,*,clock=now):
        self.opts,self.archive,self.reader,self.history,self.thermal,self.status,self.stop=opts,archive,reader,history,thermal,status,stop
        self.clock=clock;self.cursor=None

    def tick(self):
        settings=self.opts.garage
        base={"research_only":True,"actuation":False,**self.metadata()}
        if not settings.enabled:
            self.publish({**base,"state":"DISABLED"});return
        at=self.clock();end=quarter_at(at-GRACE);start=max(settings.from_utc,end-timedelta(days=self.opts.history_days))
        base.update(checked_at_utc=at.isoformat(),garage_from_utc=settings.from_utc.isoformat(),entities=settings.entities)
        if self.status.get()["database"]!="CONNECTED" or start>=end:
            self.publish({**base,"state":"WAITING"});return
        try:
            recorded={}
            climate=self.archive.read(start,end,recorded=recorded)
            recovery_start=max(start,end-RECOVERY)
            missing={}
            for t in (recovery_start+i*Q for i in range(int((end-recovery_start)/Q))):
                required=set(CHANNELS)-set(climate.get(t,{}))
                if required:missing.setdefault(t.replace(minute=0),set()).update(required)
            order=sorted(missing)
            if order:
                older=order[:-1]
                if self.cursor is not None:older=[t for t in older if t>self.cursor]+[t for t in older if t<=self.cursor]
                order=[order[-1],*older[:5]]
                units=self.reader.units()
                for hour in order:
                    if self.stop.is_set():return
                    if hour!=order[0]:self.cursor=hour
                    a,b=max(recovery_start,hour),min(end,hour+timedelta(hours=1))
                    rows=self.reader.read(a,b,missing[hour]&units)
                    if self.stop.is_set():return
                    self.archive.append(rows,self.clock())
                recorded.clear()
                climate=self.archive.read(start,end,recorded=recorded)
            latest_values={k:next(({"slot_start_utc":t.isoformat(),"value":climate[t][k],"recorded_at_utc":recorded.get((t,k))} for t in sorted(climate,reverse=True) if k in climate[t]),None) for k in CHANNELS}
            state={**base,"state":"COLLECTING","expected_quarters":int((end-start)/Q),
                   "temperature_quarters":sum("temperature" in v for v in climate.values()),
                   "humidity_quarters":sum("humidity" in v for v in climate.values()),"latest_values":latest_values}
        except Exception:
            self.publish({**base,"state":"UNAVAILABLE","error_code":"GARAGE_ARCHIVE_OR_RECORDER_ERROR"});return
        self.publish(state)
        self.after_collection(at,settings,climate,state)
    def loop(self):
        while not self.stop.is_set():
            began=self.clock()
            self.tick()
            # Anchor to UTC quarter boundaries, not process start or duration.
            # If a check crossed the next deadline, catch up immediately once.
            due=next_garage_check(began)
            self.stop.wait(max(0,(due-aware(self.clock())).total_seconds()))

    def metadata(self):
        return {}

    def publish(self,state):
        self.status.update(garage_climate=state)

    def after_collection(self,at,settings,climate,state):
        pass


class GarageWorker(GarageClimateWorker):
    """Legacy offline compatibility only; never scheduled by the add-on."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.last_attempt=None;self.last_probe=None
        self.reference_attempt=None;self.reference_latest=None;self.reference_scope=None
        self.preview_end=None;self.preview_cache=None

    def metadata(self):
        return AREAS

    def publish(self,state):
        self.status.update(garage_thermal=state)
        if state["state"] in ("DISABLED","WAITING","UNAVAILABLE"):
            self.status.update(thermal_reference_v2={**reference_metadata(),**{k:v for k,v in state.items() if k in ("state","checked_at_utc","error_code")}})

    def reference_tick(self,at,end,settings,climate):
        # Independent from automatic calibration and its schedule/acceptance.
        base={**reference_metadata(),"checked_at_utc":at.isoformat()}
        try:
            site=site_key(self.opts.weather);fireplace=self.opts.fireplace
            scope=sha256(dump([site,settings.scope,"HISTORICAL_TEMPERATURE_V1",sorted(self.opts.entities.items()),
                self.opts.shared_temperature_from.isoformat() if self.opts.shared_temperature_from is not None else None,
                reference_metadata(),fireplace.metadata() if fireplace.enabled else None]).encode()).hexdigest()
            if scope!=self.reference_scope:
                self.reference_latest=self.thermal.latest(scope,contract=REFERENCE_V2_CONTRACT)
                self.reference_scope=scope;self.reference_attempt=None
                self.preview_end=None;self.preview_cache=None
            start=max(REFERENCE_FROM,settings.from_utc,end-timedelta(days=self.opts.history_days))
            latest=self.reference_latest
            due=(self.reference_attempt is None or at-self.reference_attempt>=timedelta(hours=self.opts.learning_interval_hours))
            if latest is not None and aware(latest["window_end_utc"])>=end:due=False
            if due and end>start:
                self.reference_attempt=at
                days=max(1,ceil((end-start)/timedelta(days=1)))
                raw=self.history.quarters(end,days,historical_temperature=True)
                rad=self.thermal.radiation(site,start,end)
                radiation={t:(v,sha256(dump([secs,digest]).encode()).hexdigest()) for t,(v,secs,digest) in rad.items()}
                heat=self.thermal.minute_circuit(start,end)
                report=evaluate_reference(raw,climate,radiation,end,self.opts.history_days,settings.from_utc,heat,fireplace=fireplace)
                if self.stop.is_set():return
                self.thermal.append_run(scope,report,self.clock())
                self.reference_latest=self.thermal.latest(scope,contract=REFERENCE_V2_CONTRACT)
            # Preview on the quarter cadence; independently bounded to 36h15m.
            # No archive write and no modification to the 24h evaluation schedule.
            if self.preview_end!=end or self.preview_cache is None:
                self.preview_end=end
                self.preview_cache=self._reference_preview(at,end,settings,climate,site,fireplace)
            self.status.update(thermal_reference_v2={**base,"state":"IDLE" if self.reference_latest else "WAITING",
                "latest":self.reference_latest,"preview":self.preview_cache})
        except Exception:
            self.status.update(thermal_reference_v2={**base,"state":"UNAVAILABLE","error_code":"REFERENCE_V2_INPUT_ERROR"})

    def _reference_preview(self,at,end,settings,climate,site,fireplace):
        try:
            start=max(REFERENCE_FROM,settings.from_utc,end-PREVIEW_LOOKBACK)
            if end<=start:return {"state":"INSUFFICIENT_PREVIEW_HISTORY","points":[],"checked_at_utc":at.isoformat()}
            raw=self.history.quarters(end,max(1,ceil((end-start)/timedelta(days=1))),historical_temperature=True)
            rad=self.thermal.radiation(site,start,end)
            radiation={t:(v,digest) for t,(v,_,digest) in rad.items()}
            heat=self.thermal.minute_circuit(start,end)
            result=reference_preview(raw,climate,radiation,end,settings.from_utc,heat,fireplace=fireplace)
            return {**result,"checked_at_utc":at.isoformat()}
        except Exception:
            # A visualisation failure does not alter automatic or reference evaluation.
            return {"state":"UNAVAILABLE","points":[],"checked_at_utc":at.isoformat(),"error_code":"REFERENCE_PREVIEW_INPUT_ERROR"}

    def after_collection(self,at,settings,climate,state):
        if not self.opts.thermal_calibration_enabled or not self.opts.weather.enabled:
            self.status.update(thermal_reference_v2={**reference_metadata(),"state":"DISABLED"});return
        thermal_end=quarter_at(at-RADIATION_GRACE)
        if thermal_end<=settings.from_utc:return
        try:
            site=site_key(self.opts.weather);fireplace=self.opts.fireplace
            scope=sha256(dump([site,settings.scope,"HISTORICAL_TEMPERATURE_V1",sorted(self.opts.entities.items()),
                self.opts.shared_temperature_from.isoformat() if self.opts.shared_temperature_from is not None else None,
                TWO_ZONE_CONTRACT,fireplace.metadata() if fireplace.enabled else None]).encode()).hexdigest()
            latest=self.thermal.latest(scope,contract=TWO_ZONE_CONTRACT)
            accepted=self.thermal.latest(scope,accepted=True,contract=TWO_ZONE_CONTRACT)
            due=latest is None or at-aware(latest["finished_at_utc"])>=timedelta(hours=self.opts.learning_interval_hours)
            probe=retry_probe_due(latest,at,self.last_probe)
            if (due or probe) and (self.last_attempt is None or at-self.last_attempt>=timedelta(minutes=15)):
                self.last_probe=at
                model_start=max(settings.from_utc,thermal_end-timedelta(days=self.opts.history_days))
                raw=self.history.quarters(thermal_end,self.opts.history_days,historical_temperature=True)
                rad=self.thermal.radiation(site,model_start,thermal_end)
                radiation={t:(v,sha256(dump([secs,digest]).encode()).hexdigest()) for t,(v,secs,digest) in rad.items()}
                heat=self.thermal.minute_circuit(model_start,thermal_end)
                model_climate=self.archive.read(model_start,thermal_end)
                if due or retry_data_ready(latest,usable_input_stamps(raw,radiation,thermal_end,
                        self.opts.history_days,heat,model_climate,model_start)):
                    self.last_attempt=at
                    report=evaluate_two_zone(raw,model_climate,radiation,thermal_end,self.opts.history_days,settings.from_utc,heat,fireplace=fireplace)
                    if self.stop.is_set():return
                    self.thermal.append_run(scope,report,self.clock())
                    latest=self.thermal.latest(scope,contract=TWO_ZONE_CONTRACT)
                    accepted=self.thermal.latest(scope,accepted=True,contract=TWO_ZONE_CONTRACT)
            self.status.update(garage_thermal={**state,"state":"IDLE","latest":latest,"accepted":accepted})
        except Exception:
            self.status.update(garage_thermal={**state,"state":"CALIBRATION_UNAVAILABLE","error_code":"GARAGE_THERMAL_INPUT_ERROR"})

        if not self.stop.is_set():self.reference_tick(at,thermal_end,settings,climate)

