"""Bounded, independent Recorder backfill. No actuator or live sample writes."""
from datetime import datetime, timedelta
import json
import logging
import urllib.request
from urllib.parse import urlencode, quote, urlsplit, parse_qs
from .learning_data import (UTC, MINUTE, HOUR, hour_at, aware, validate_entities,
                            get_states, NoRedirect, MAX_RESPONSE, HP_CHANNELS)
from .history_seed import build_seed, HOUR_FIELDS
from .telemetry import UNITS, LIMITS, EVENT_KEYS, event_index, event_states, numeric_index
from .data import scalar

BASE="http://supervisor/core/api"
STATS=BASE+"/services/recorder/get_statistics?return_response"
INTERVAL=timedelta(minutes=15)
GRACE=timedelta(minutes=15)
MAX_HOURS=6
LOG=logging.getLogger("ems-gpt-hp")
FLAGS_VALID=({"ON","OFF"},{"ROOM","TANK"},{"HEATING","COOLING"},
             {"ON","OFF"},{"ON","OFF"},{"ON","OFF"})

def stamp(value):
    if not isinstance(value,str):raise ValueError("Recorder timestamp")
    t=datetime.fromisoformat(value.replace("Z","+00:00"))
    if t.tzinfo is None:raise ValueError("Recorder timestamp without timezone")
    return int(t.timestamp()*1000)

def request_json(token,url,body=None):
    if not token:raise ValueError("Supervisor token missing")
    path=urlsplit(url)
    if body is not None:
        if url!=STATS:raise ValueError("Recorder endpoint denied")
    elif (path.scheme!="http" or path.netloc!="supervisor"
          or not path.path.startswith("/core/api/history/period/")
          or set(parse_qs(path.query))!={"filter_entity_id","end_time"} or path.fragment):
        raise ValueError("Recorder endpoint denied")
    req=urllib.request.Request(url,method="POST" if body is not None else "GET",
        headers={"Authorization":"Bearer "+token,"Content-Type":"application/json","Accept":"application/json"},
        data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=15) as response:
        payload=response.read(MAX_RESPONSE+1)
    if len(payload)>MAX_RESPONSE:raise ValueError("Recorder response limit")
    return json.loads(payload)

class RecorderReader:
    def __init__(self,token,mapping,*,request=request_json,state_reader=get_states):
        self.token=token;self.mapping=validate_entities(mapping)
        self.request=request;self.state_reader=state_reader

    def _units(self):
        # The Recorder API converts to current display units; require explicit
        # exact units on the configured sensors, also explicitly set power units.
        states=self.state_reader(self.token,self.mapping)
        seen={}
        for state in states:
            eid=state.get("entity_id")
            if eid in seen:raise ValueError("duplicate state")
            seen[eid]=state.get("attributes",{}).get("unit_of_measurement")
        return {k for k,u in UNITS.items() if seen.get(self.mapping[k])==u}

    def _statistics(self,start,end,period,valid,keys):
        result={}
        size=300000 if period=="5minute" else 3600000
        lo,hi=stamp(start.isoformat()),stamp(end.isoformat())
        for power in ("kW","W"):
            selected=[k for k in keys if k in valid and
                      (UNITS[k]=="kW" if power=="kW" else UNITS[k]!="kW")]
            if not selected:continue
            ids=[self.mapping[k] for k in selected]
            response=self.request(self.token,STATS,dict(start_time=start.isoformat(),end_time=end.isoformat(),
                statistic_ids=ids,period=period,types=["mean"],units={"power":power}))
            data=response["service_response"]["statistics"]
            if not isinstance(data,dict) or not set(data)<=set(ids):raise ValueError("unexpected statistics")
            for k,eid in zip(selected,ids):
                rows=[];seen=set()
                for r in data.get(eid,[]):
                    a,b=stamp(r["start"]),stamp(r["end"])
                    if a%size or b-a!=size or not lo<=a<b<=hi or a in seen:
                        raise ValueError("invalid interval")
                    seen.add(a);v=scalar(r.get("mean"))
                    # A bad channel value is missing, never a manufactured zero.
                    if v is not None and not LIMITS[k][0]<=v<=LIMITS[k][1]:v=None
                    rows.append([a,b,v])
                result[k]={"unit":UNITS[k],"rows":rows}
        return result

    def _events(self,start,end):
        ids={self.mapping[k]:k for k in EVENT_KEYS}
        url=BASE+"/history/period/"+quote(start.isoformat(),safe="")+ "?" + urlencode({
            "filter_entity_id":",".join(ids),"end_time":end.isoformat()})
        raw=self.request(self.token,url)
        if not isinstance(raw,list):raise ValueError("invalid history")
        result={};lo=stamp(start.isoformat());hi=stamp(end.isoformat())
        for records in raw:
            if not records:continue
            eid=records[0]["entity_id"]
            if eid not in ids or ids[eid] in result:raise ValueError("unexpected history entity")
            seq=[]
            for r in records:
                if r.get("entity_id")!=eid:raise ValueError("mixed entity history")
                t=stamp(r["last_updated"])
                if t>=hi:continue
                if t<lo:
                    # Only an actual boundary snapshot from HA is accepted.
                    # REST supplies it with last_updated set to requested start.
                    continue
                value=str(r["state"]).upper()
                if seq and t<seq[-1][0]:raise ValueError("event order")
                if seq and t==seq[-1][0]:
                    if value!=seq[-1][1]:raise ValueError("conflicting flag")
                    continue
                if not seq or value!=seq[-1][1]:seq.append([t,value])
            result[ids[eid]]=seq
        return result

    def window(self,start,*,hour=True,quarters=True):
        end=start+HOUR
        if start!=hour_at(start):raise ValueError("unaligned Recorder window")
        valid=self._units()
        five=self._statistics(start,end,"5minute",valid,UNITS if quarters else HOUR_FIELDS)
        hourly=self._statistics(start,end,"hour",valid,HOUR_FIELDS) if hour else {}
        events=self._events(start,end) if quarters else {}
        return {"five":five,"hour":hourly},events

def recover_rows(data,events,start,targets,now):
    end=start+HOUR
    q,h=build_seed(data,events,start,end,start,end,now=now)
    flags=event_index(events)
    def valid_flags(t):
        a=stamp(t.isoformat());b=a+900000
        return all(event_states(flags[k],a,b)<=valid for k,valid in zip(EVENT_KEYS,FLAGS_VALID))
    q=[r for r in q if r["slot_start_utc"] in targets["quarters"] and r["mode"]!="UNKNOWN"
       and all(r[k] is not None for k in HP_CHANNELS) and valid_flags(r["slot_start_utc"])]
    # For each hourly field require all twelve native five-minute means as
    # coverage evidence, plus the independent native hourly statistic.
    ni=numeric_index(data["five"]);a=stamp(start.isoformat())
    for r in h:
        for k,field in HOUR_FIELDS.items():
            if any(ni[k].get(a+i*300000) is None for i in range(12)):r[field]=None
    h=[r for r in h if targets["hour"] and r["co_electric_kwh"] is not None and r["outdoor_c"] is not None]
    return q,h

class RecoveryWorker:
    def __init__(self,opts,store,status,stop,*,reader,clock):
        self.opts=opts;self.store=store;self.status=status;self.stop=stop
        self.reader=reader;self.clock=clock;self.last=None;self.cursor=None
        self.totals={"quarters":0,"hours":0}

    def tick(self):
        self.status.update(recovery_lookback_hours=self.opts.recorder_recovery_hours)
        if not self.opts.recorder_recovery_enabled:
            self.status.update(recovery="DISABLED");return
        at=self.clock();s=self.status.get()
        if s["database"]!="CONNECTED" or not s["finalized_minute_utc"]:return
        if self.last is not None and at-self.last<INTERVAL:return
        self.last=at
        end=hour_at(min(at-GRACE,aware(s["finalized_minute_utc"])+MINUTE))
        earliest=at-timedelta(hours=self.opts.recorder_recovery_hours)
        start=hour_at(earliest)
        if start<earliest:start+=HOUR
        if start>=end:return
        self.status.update(recovery="SCANNING",recovery_checked_utc=at.isoformat(),recovery_error_code=None)
        stage="SQL_HISTORY_READ_FAILED"
        try:
            targets=self.store.recovery_targets(start,end)
            order=sorted(targets)
            # Round-robin, older gaps first; unfillable windows cannot starve others.
            if self.cursor is not None:
                order=[t for t in order if t>self.cursor]+[t for t in order if t<=self.cursor]
            missing=0;processed=0
            for t in order[:MAX_HOURS]:
                if self.stop.is_set():return
                # Rotate past an individually broken window even on failure.
                self.cursor=t
                target=targets[t];stage="RECORDER_READ_FAILED"
                data,events=self.reader.window(t,hour=target["hour"],quarters=bool(target["quarters"]))
                q,h=recover_rows(data,events,t,target,at)
                missing+=len(target["quarters"])+int(target["hour"])-len(q)-len(h)
                if self.stop.is_set():return
                stage="SQL_HISTORY_WRITE_FAILED"
                counts=self.store.insert_recovered_history(q,h) if q or h else {"quarters":0,"hours":0}
                for k,v in counts.items():self.totals[k]+=v
                self.status.update(recovery_imported=dict(self.totals))
                self.cursor=t;processed+=1
            self.status.update(recovery="GAPS_REMAIN" if missing or len(order)>processed else "IDLE",
                               recovery_windows_pending=max(0,len(order)-processed),
                               recovery_unrecoverable=missing)
        except Exception:
            self.status.update(recovery="ERROR",recovery_error_code=stage)
            LOG.warning("HP Recorder recovery failed reason=%s; live collector independent",stage)

    def loop(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(60)
