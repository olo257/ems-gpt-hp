"""Bounded, independent Recorder backfill. No actuator or live sample writes."""
from datetime import datetime, timedelta
import json
import logging
from statistics import mean
import urllib.request
from urllib.parse import urlencode, quote, urlsplit, parse_qs
from .learning_data import (UTC, MINUTE, HOUR, hour_at, quarter_at, aware, validate_entities,
                            get_states, NoRedirect, MAX_RESPONSE, HP_CHANNELS)
from .history_seed import build_seed, HOUR_FIELDS, FLAG_BRIDGED_SOURCE
from .telemetry import UNITS, LIMITS, EVENT_KEYS, event_index, event_states, numeric_index, FIVE_MS, QUARTER_MS
from .data import scalar, SLOT
from .shared_temperature import active as temperature_active, CHANNELS as TEMPERATURE_CHANNELS
from .learning_store import ROOM_SOURCES, ROOM_HELD_SOURCE, RecoverySchemaMissing, room_value

BASE="http://supervisor/core/api"
STATS=BASE+"/services/recorder/get_statistics?return_response"
INTERVAL=timedelta(minutes=15)
GRACE=timedelta(minutes=15)
RECENT_INTERVAL=timedelta(minutes=5)
RECENT_GRACE=timedelta(minutes=5)
MAX_HOURS=6
MAX_FLAG_GAP_MS=5000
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
                statistic_ids=list(dict.fromkeys(ids)),period=period,types=["mean"],units={"power":power}))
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

    def room_window(self,start,*,hour=True):
        """Read room statistics, the Recorder state at the requested start,
        and subsequent transitions. The initial (possibly synthesized) state
        proves continuity at the boundary, not the age of a physical report.
        No fixed lookback or expiry applies to a known constant room state.
        """
        if start!=hour_at(start):raise ValueError("unaligned room window")
        end=start+HOUR
        valid=self._units()
        if "room" not in valid:return {},{},[]
        five=self._statistics(start,end,"5minute",valid,("room",))
        hourly=self._statistics(start,end,"hour",valid,("room",)) if hour else {}
        lo=start
        eid=self.mapping["room"]
        url=BASE+"/history/period/"+quote(lo.isoformat(),safe="")+"?"+urlencode({
            "filter_entity_id":eid,"end_time":end.isoformat()})
        raw=self.request(self.token,url)
        if not isinstance(raw,list) or len(raw)>1:raise ValueError("invalid room history")
        seq=[];lower,upper=stamp(lo.isoformat()),stamp(end.isoformat())
        for records in raw:
            for r in records:
                if r.get("entity_id")!=eid:raise ValueError("unexpected room history entity")
                t=stamp(r["last_updated"])
                if t>=upper:continue
                # HA may return the state at start with its original timestamp
                # or with a synthesized boundary timestamp. Accept the single
                # predecessor; never extrapolate from a later state backwards.
                if t<lower and seq:
                    raise ValueError("unexpected room predecessor")
                attrs=r.get("attributes") or {}
                v=room_value(r.get("state")) if attrs.get("unit_of_measurement")==UNITS["room"] else None
                if seq and t<=seq[-1][0]:
                    if t==seq[-1][0] and v==seq[-1][1]:continue
                    raise ValueError("room history order")
                seq.append((t,v))
        return five,hourly,seq

    def quarter(self,start,*,shared=False):
        """Read only one closed native quarter, with no hourly statistic."""
        if start!=quarter_at(start):raise ValueError("unaligned Recorder quarter")
        end=start+SLOT
        valid=self._units()
        keys=tuple(k for k in UNITS if not shared or k not in TEMPERATURE_CHANNELS)
        return {"five":self._statistics(start,end,"5minute",valid,keys),"hour":{}},self._events(start,end)

    def window(self,start,*,hour=True,quarters=True,shared=False):
        end=start+HOUR
        if start!=hour_at(start):raise ValueError("unaligned Recorder window")
        valid=self._units()
        five_keys=UNITS if quarters else HOUR_FIELDS
        hour_keys=HOUR_FIELDS
        if shared:
            five_keys=tuple(k for k in five_keys if k not in TEMPERATURE_CHANNELS)
            hour_keys=tuple(k for k in hour_keys if k not in TEMPERATURE_CHANNELS)
        five=self._statistics(start,end,"5minute",valid,five_keys)
        hourly=self._statistics(start,end,"hour",valid,hour_keys) if hour else {}
        events=self._events(start,end) if quarters else {}
        return {"five":five,"hour":hourly},events

def bridge_recorder_flags(events, complete_quarters):
    """Repair only explicitly bracketed UNKNOWN runs in complete native quarters.

    An eligible quarter has stable, valid known states on all six flags.
    UNKNOWN is the only tolerated sentinel; UNAVAILABLE, missing boundaries,
    conflicting states, and intervals spanning a quarter remain gaps.
    The union of UNKNOWN durations across all channels is limited to 5s
    per quarter (simultaneous sensor outages count once).
    Input history and measured numeric data are never modified.
    """
    index=event_index(events)
    candidates={}
    for key,allowed in zip(EVENT_KEYS,FLAGS_VALID):
        times,states=index[key];i=0
        while i<len(states):
            if states[i]!="UNKNOWN":
                i+=1;continue
            j=i+1
            while j<len(states) and states[j]=="UNKNOWN":j+=1
            if i>0 and j<len(states) and states[i-1] in allowed and states[j]==states[i-1]:
                a,b=times[i],times[j]
                q=a-a%QUARTER_MS
                if q in complete_quarters and 0<b-a<=MAX_FLAG_GAP_MS and b<=q+QUARTER_MS:
                    candidates.setdefault(q,[]).append((key,i,j,a,b))
            i=j
    removals={k:set() for k in EVENT_KEYS};bridged=set()
    for q,runs in candidates.items():
        # Do not infer a stable operating mode around a known transition.
        if any(len(known:=event_states(index[k],q,q+QUARTER_MS)-{"UNKNOWN"})!=1
               or not known<=allowed for k,allowed in zip(EVENT_KEYS,FLAGS_VALID)):
            continue
        intervals=sorted((a,b) for _,_,_,a,b in runs)
        total=0;last=intervals[0][0]
        for a,b in intervals:
            total+=max(0,b-max(a,last));last=max(last,b)
        if total>MAX_FLAG_GAP_MS:continue
        proposed={k:set() for k in EVENT_KEYS}
        for key,i,j,_,_ in runs:proposed[key].update(range(i,j))
        # All six flags must have exactly one valid state throughout after repair.
        for key,allowed in zip(EVENT_KEYS,FLAGS_VALID):
            times,states=index[key]
            cleaned=[(t,v) for i,(t,v) in enumerate(zip(times,states)) if i not in proposed[key]]
            remaining=event_states(([t for t,_ in cleaned],[v for _,v in cleaned]),q,q+QUARTER_MS)
            if len(remaining)!=1 or not remaining<=allowed:break
        else:
            for key,indices in proposed.items():removals[key].update(indices)
            bridged.add(q)
    cleaned={key:[[t,v] for i,(t,v) in enumerate(zip(*index[key])) if i not in removals[key]]
             for key in EVENT_KEYS}
    return cleaned,bridged

def recover_rows(data,events,start,targets,now,*,shared=False,quarter_only=False):
    end=start+(SLOT if quarter_only else HOUR)
    if quarter_only and (start!=quarter_at(start) or targets["hour"] or not targets["quarters"]<={start} or data["hour"]):
        raise ValueError("quarter-only recovery must not include hourly data")
    required=HP_CHANNELS-{"outdoor"} if shared else HP_CHANNELS
    ni=numeric_index(data["five"])
    complete={stamp(t.isoformat()) for t in targets["quarters"] if start<=t<end and
              all(ni[k].get(stamp(t.isoformat())+i*FIVE_MS) is not None
                  for k in required for i in range(3))}
    eligible_events,bridged=bridge_recorder_flags(events,complete)
    # build_seed requires closed hour bounds even if there are no hourly rows.
    h_start,h_end=(hour_at(start)-HOUR,hour_at(start)) if quarter_only else (start,end)
    q,h=build_seed(data,eligible_events,start,end,h_start,h_end,now=now)
    flags=event_index(eligible_events)
    def valid_flags(t):
        a=stamp(t.isoformat());b=a+900000
        return all(event_states(flags[k],a,b)<=valid for k,valid in zip(EVENT_KEYS,FLAGS_VALID))
    q=[r for r in q if r["slot_start_utc"] in targets["quarters"] and r["mode"]!="UNKNOWN"
       and all(r[k] is not None for k in required) and valid_flags(r["slot_start_utc"])]
    for r in q:
        if stamp(r["slot_start_utc"].isoformat()) in bridged:
            r["source"]=FLAG_BRIDGED_SOURCE
            # The flag repair cannot certify the Zigbee report freshness.
            # Preserve live room data or independently validated room history
            # via Store.augment_room_history rather than a stale statistic.
            r["room"]=None
    # For each hourly field require all twelve native five-minute means as
    # coverage evidence, plus the independent native hourly statistic.
    a=stamp(start.isoformat())
    for r in h:
        for k,field in HOUR_FIELDS.items():
            if any(ni[k].get(a+i*300000) is None for i in range(12)):r[field]=None
    h=[r for r in h if targets["hour"] and r["co_electric_kwh"] is not None and (shared or r["outdoor_c"] is not None)]
    if shared:
        for r in q:r["room"]=r["outdoor"]=None
        for r in h:r["room_c"]=r["outdoor_c"]=None
    return q,h

class RecoveryWorker:
    def __init__(self,opts,store,status,stop,*,reader,clock):
        self.opts=opts;self.store=store;self.status=status;self.stop=stop
        self.reader=reader;self.clock=clock;self.last=None;self.cursor=None;self.last_recent=None
        self.totals={"quarters":0,"hours":0}

    def _recent(self,at,finalized,hour_end):
        # The fast lane covers only closed quarters not yet eligible for the
        # whole-hour worker. Native statistics get five minutes to settle.
        end=quarter_at(min(at-RECENT_GRACE,finalized))
        start=max(hour_end,end-HOUR)
        if start>=end:
            # There is no eligible quarter in the fast lane; older gaps are
            # now owned by the hourly scheduler.
            self.status.update(recent_recovery="IDLE",recent_recovery_pending=0,recent_recovery_error_code=None)
            return
        if self.last_recent is not None and at-self.last_recent<RECENT_INTERVAL:return
        self.last_recent=at
        self.status.update(recent_recovery="SCANNING",recent_recovery_checked_utc=at.isoformat(),recent_recovery_error_code=None)
        stage="SQL_HISTORY_READ_FAILED"
        try:
            targets=self.store.recovery_quarter_targets(start,end)
            for t in sorted(targets,reverse=True):
                if self.stop.is_set():return
                shared=temperature_active(t,getattr(self.opts,"shared_temperature_from",None))
                stage="RECORDER_READ_FAILED"
                data,events=self.reader.quarter(t,shared=shared)
                q,h=recover_rows(data,events,t,{"quarters":{t},"hour":False},at,shared=shared,quarter_only=True)
                if self.stop.is_set():return
                if q:
                    stage="SQL_HISTORY_WRITE_FAILED"
                    counts=self.store.insert_recovered_history(q,h)
                    for k,v in counts.items():self.totals[k]+=v
                    self.status.update(recovery_imported=dict(self.totals))
            stage="SQL_HISTORY_READ_FAILED"
            pending=len(self.store.recovery_quarter_targets(start,end)) if targets else 0
            self.status.update(recent_recovery="GAPS_REMAIN" if pending else "IDLE",recent_recovery_pending=pending)
        except Exception as exc:
            code="RECOVERY_SCHEMA_REQUIRED" if isinstance(exc,RecoverySchemaMissing) else stage
            self.status.update(recent_recovery="ERROR",recent_recovery_error_code=code,recent_recovery_pending=None)
            LOG.warning("HP recent quarter recovery failed reason=%s; hourly recovery independent",code)

    def tick(self):
        self.status.update(recovery_lookback_hours=self.opts.recorder_recovery_hours)
        if not self.opts.recorder_recovery_enabled:
            self.status.update(recovery="DISABLED",recent_recovery="DISABLED");return
        at=self.clock();s=self.status.get()
        if s["database"]!="CONNECTED" or not s["finalized_minute_utc"]:return
        finalized=aware(s["finalized_minute_utc"])+MINUTE
        end=hour_at(min(at-GRACE,finalized))
        self._recent(at,finalized,end)
        if self.stop.is_set() or self.last is not None and at-self.last<INTERVAL:return
        self.last=at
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
                shared=temperature_active(t,getattr(self.opts,"shared_temperature_from",None))
                kwargs={"hour":target["hour"],"quarters":bool(target["quarters"])}
                if shared:kwargs["shared"]=True
                data,events=self.reader.window(t,**kwargs)
                q,h=recover_rows(data,events,t,target,at,shared=shared)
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
        except RecoverySchemaMissing:
            code="RECOVERY_SCHEMA_REQUIRED"
            self.status.update(recovery="ERROR",recovery_error_code=code)
            LOG.warning("HP Recorder recovery failed reason=%s; apply sql/history_recovery.sql and required SELECT/INSERT grants",code)
        except Exception:
            self.status.update(recovery="ERROR",recovery_error_code=stage)
            LOG.warning("HP Recorder recovery failed reason=%s; live collector independent",stage)

    def loop(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(60)


def room_window_valid(events,a,b):
    """Known valid Recorder state throughout [a,b), irrespective of its age.

    A valid state at or before a is required. Invalid/unavailable events
    invalidate the affected interval. A transition at b belongs to the next
    interval; a later observation cannot establish an earlier state.
    """
    before=[v for t,v in events if t<=a]
    if not before or room_value(before[-1]) is None:return False
    return all(room_value(v) is not None for t,v in events if a<t<b)


def held_room_value(events,a,b):
    """Known constant Recorder state, not an extrapolation from later data."""
    if not room_window_valid(events,a,b):return None
    v=room_value([v for t,v in events if t<=a][-1])
    if v is None or any(room_value(x)!=v for t,x in events if a<t<b):return None
    return v


def recover_room_rows(five,hourly,events,start,targets,now,entity_id):
    """Prefer native statistics; fill missing statistics only with a proven
    continuous constant HA state. Never replace a native or stored value.
    """
    if start!=hour_at(start) or start+HOUR>now:raise ValueError("invalid closed room window")
    ni=numeric_index(five)["room"]
    hour_rows=hourly.get("room",{"unit":UNITS["room"],"rows":[]})
    if hour_rows["unit"]!=UNITS["room"]:raise ValueError("invalid hourly room unit")
    a=stamp(start.isoformat())
    if any(b<=a for (a,_),(b,_) in zip(events,events[1:])):raise ValueError("room history order")
    known={};rows=[]
    def add(t,period,val,source):
        if room_value(val) is not None:
            rows.append(dict(entity_id=entity_id,period_minutes=period,period_start_utc=t,
                             room_c=val,source=source,imported_at_utc=now))
    def consistent(vals,v):
        return v is not None and all(x is None or abs(x-v)<=1e-6 for x in vals)
    for i in range(4):
        t=start+i*timedelta(minutes=15);lo=a+i*900000
        vals=[ni.get(lo+j*300000) for j in range(3)]
        if all(v is not None for v in vals) and room_window_valid(events,lo,lo+900000):
            known[t]=(mean(vals),ROOM_SOURCES[15])
        else:
            held=held_room_value(events,lo,lo+900000)
            if consistent(vals,held):
                known[t]=(held,ROOM_HELD_SOURCE)
        if t in known and t in targets["quarters"]:add(t,15,*known[t])
    native=None;seen=set()
    for lo,hi,v in hour_rows["rows"]:
        if lo!=a or hi-lo!=3600000 or lo in seen:raise ValueError("misaligned/duplicate room hour")
        seen.add(lo);native=room_value(v)
    if targets["hour"] and len(known)==4:
        held=held_room_value(events,a,a+3600000)
        all_native=all(source==ROOM_SOURCES[15] for _,source in known.values())
        values=[v for v,_ in known.values()]
        if native is not None and all_native:
            add(start,60,native,ROOM_SOURCES[60])
        elif consistent(values+[native],held):
            add(start,60,held,ROOM_HELD_SOURCE)
    return rows

class RoomRecoveryWorker:
    """Independent, bounded temperature-only backfill; failure never blocks HP."""
    def __init__(self,opts,store,status,stop,*,reader,clock):
        self.opts=opts;self.store=store;self.status=status;self.stop=stop
        self.reader=reader;self.clock=clock;self.last=None;self.cursor=None
        self.totals={"quarters":0,"hours":0}

    def tick(self):
        if not self.opts.recorder_recovery_enabled:
            self.status.update(room_recovery="DISABLED");return
        at=self.clock();s=self.status.get()
        if s["database"]!="CONNECTED" or not s["finalized_minute_utc"]:return
        if self.last is not None and at-self.last<INTERVAL:return
        self.last=at
        end=hour_at(min(at-GRACE,aware(s["finalized_minute_utc"])+MINUTE))
        start=end-timedelta(hours=self.opts.recorder_recovery_hours)
        cutover=getattr(self.opts,"shared_temperature_from",None)
        if cutover is not None:
            end=min(end,cutover)
            if start>=end:
                self.status.update(room_recovery="SHARED_CORE",room_recovery_checked_utc=at.isoformat(),
                    room_recovery_error_code=None,room_recovery_pending=0,room_recovery_unrecoverable=0)
                return
        self.status.update(room_recovery="SCANNING",room_recovery_checked_utc=at.isoformat(),room_recovery_error_code=None)
        stage="ROOM_HISTORY_READ_FAILED"
        try:
            targets=self.store.room_recovery_targets(start,end)
            order=sorted(targets)
            if self.cursor is not None:order=[t for t in order if t>self.cursor]+[t for t in order if t<=self.cursor]
            missing=0;processed=0
            for t in order[:MAX_HOURS]:
                if self.stop.is_set():return
                self.cursor=t;target=targets[t];stage="ROOM_RECORDER_READ_FAILED"
                five,hourly,events=self.reader.room_window(t,hour=target["hour"])
                rows=recover_room_rows(five,hourly,events,t,target,at,self.opts.entities["room"])
                missing+=len(target["quarters"])+int(target["hour"])-len(rows)
                if self.stop.is_set():return
                stage="ROOM_HISTORY_WRITE_FAILED"
                counts=self.store.insert_room_history(rows) if rows else {"quarters":0,"hours":0}
                for k,v in counts.items():self.totals[k]+=v
                self.status.update(room_recovery_imported=dict(self.totals));processed+=1
            self.status.update(room_recovery="GAPS_REMAIN" if missing or len(order)>processed else "IDLE",
                               room_recovery_pending=max(0,len(order)-processed),room_recovery_unrecoverable=missing)
        except Exception as exc:
            code="ROOM_SCHEMA_OR_PERMISSION" if stage=="ROOM_HISTORY_READ_FAILED" and exc.args and exc.args[0] in (1142,1146,1044) else stage
            self.status.update(room_recovery="ERROR",room_recovery_error_code=code)
            LOG.warning("HP room Recorder recovery failed reason=%s; collector independent",code)

    def loop(self):
        while not self.stop.is_set():
            self.tick();self.stop.wait(60)

