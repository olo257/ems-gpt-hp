"""MariaDB boundary for the additive HP learning schema.

Runtime never executes DDL, DELETE, TRUNCATE, or a Core write. All statements
target fixed whitelisted tables; only the optional UTC calendar is read.
"""
from __future__ import annotations
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
import json
import logging
import re
import uuid
from .learning_data import (aware, sqltime, minute_at, quarter_at, hour_at, day_bounds,
                            aggregate_slot, summarize, NUMERIC, FLAGS, ENERGY_KEYS, HOUR, MINUTE, UTC)
from .data import SLOT, scalar
from .history_seed import QUARTER_SOURCE,QUARTER_SOURCES,FLAG_BRIDGED_SOURCE,HOUR_SOURCE,LIVE_SOURCE,HOUR_FIELDS
from .forecast_inputs import A_MODEL_KIND, select_rows
from .telemetry import UNITS, MODES, LIMITS
from .learning_data import HP_CHANNELS, ENTITY_PATTERN
from .temperature_view import read_temperature_view
from .shared_temperature import (SOURCE as TEMPERATURE_SOURCE, ESTIMATED_SOURCE, TABLE as TEMPERATURE_TABLE,
    active as temperature_active, validated as temperature_value, overlay_quarters, overlay_hours)

LOG=logging.getLogger("ems-gpt-hp")
PREFIX="ems_gpt_hp_"
ROOM_SOURCES={15:"HA_ROOM_RECORDER_5MIN",60:"HA_ROOM_RECORDER_HOUR"}
ROOM_HELD_SOURCE="HA_ROOM_RECORDER_HELD"
ROOM_COLS=("entity_id","period_minutes","period_start_utc","room_c","source","imported_at_utc")
ROOM_SCHEMA_ERRORS=(1142,1146,1044)

def room_value(value):
    try:v=scalar(value)
    except (ValueError,TypeError,OverflowError):return None
    return v if v is not None and LIMITS["room"][0]<=v<=LIMITS["room"][1] else None

FIELDS={
 "schema":("id","schema_version","installed_at_utc"),
 "samples":("minute_start_utc","captured_at_utc",*NUMERIC,*FLAGS,"numeric_present","quality_json"),
 "slot_15":("slot_start_utc","core_slot_id","sample_count","expected_samples","quality_status",*NUMERIC,
            "signed_water_proxy_kw","mode",*ENERGY_KEYS,"defrost_sample_minutes","updated_at_utc"),
}
AGG=("expected_slots","observed_slots","complete_slots",*ENERGY_KEYS,
     "known_co_electric_kwh","known_co_thermal_kwh","cop","room_c","outdoor_c","supply_c",
     "defrost_sample_minutes","updated_at_utc")
FIELDS.update({
 "hourly":("hour_start_utc",*AGG),
 "daily":("local_day","day_start_utc","day_end_utc",*AGG),
 "runs":("run_id","started_at_utc","finished_at_utc","status","history_start_utc","history_end_utc",
         "training_slots","hybrid_status","physical_status","report_json"),
 "models":("model_id","run_id","model_kind","equipment_model","trained_until_utc",
           "validated_through_utc","created_at_utc","status","model_json"),
 "forecast_batches":("forecast_id","issued_at_utc","model_kind","source","status","training_examples","horizon_hours"),
 "forecast_hourly":("forecast_id","hour_start_utc","candidate_kwh","core_hourly_proxy_kwh","persistence_kwh"),
 "forecast_slots":("forecast_id","slot_start_utc","candidate_kwh","core_proxy_kwh","persistence_kwh")
})
IDENT=re.compile(r"^[A-Za-z0-9_]{1,64}$")
HNAME=re.compile(r"^[a-zA-Z0-9_.:\-]{1,253}$")

@dataclass(frozen=True)
class DBConfig:
    host:str
    port:int
    database:str
    user:str
    password:str
    calendar:bool=True
    def __post_init__(self):
        if not HNAME.fullmatch(self.host) or not IDENT.fullmatch(self.database) or not IDENT.fullmatch(self.user):
            raise ValueError("invalid database configuration")
        if not isinstance(self.port,int) or not 1<=self.port<=65535:
            raise ValueError("invalid database port")
        if not isinstance(self.password,str):
            raise ValueError("password must be a string")

def _value(value):
    return sqltime(value) if isinstance(value,datetime) else value

def _insert(cur,table,row,*,upsert=False,immutable=False):
    if table not in FIELDS or table=="schema" or set(row)!=set(FIELDS[table]):
        raise ValueError("invalid HP write target/columns")
    columns=FIELDS[table]
    names=",".join("`"+k+"`" for k in columns)
    marks=",".join(["%s"]*len(columns))
    query=f"INSERT INTO {PREFIX+table} ({names}) VALUES ({marks})"
    if immutable:
        if table!="samples":raise ValueError("immutable applies to minute samples")
        query+=" ON DUPLICATE KEY UPDATE minute_start_utc=minute_start_utc"
    elif upsert:
        if table not in {"slot_15","hourly","daily"}:
            raise ValueError("upsert denied")
        query+=" ON DUPLICATE KEY UPDATE "+",".join(f"`{k}`=VALUES(`{k}`)" for k in columns[1:])
    cur.execute(query,tuple(_value(row[k]) for k in columns))

def _json(obj):
    return json.dumps(obj,allow_nan=False,ensure_ascii=False,separators=(",",":"))

def _report_json(value):
    try:return json.loads(value)
    except (ValueError,TypeError):return {}

def reliable_live(row,key,shared_from=None):
    shared=temperature_active(row[key],shared_from)
    channels=HP_CHANNELS-{"outdoor"} if shared else HP_CHANNELS
    if key=="slot_start_utc":
        return (row.get("sample_count")==15 and row.get("mode") not in (None,"UNKNOWN")
                and all(row.get(k) is not None for k in channels))
    if key=="hour_start_utc":
        return row.get("co_electric_kwh") is not None and (shared or row.get("outdoor_c") is not None)
    raise ValueError("invalid boundary")

def reliable_history(row,key,shared_from=None):
    """Only complete imported/recovered Recorder rows cover a boundary."""
    shared=temperature_active(row[key],shared_from)
    channels=HP_CHANNELS-{"outdoor"} if shared else HP_CHANNELS
    if key=="slot_start_utc":
        return row.get("mode") not in (None,"UNKNOWN") and all(row.get(k) is not None for k in channels)
    if key=="hour_start_utc":
        return row.get("co_electric_kwh") is not None and (shared or row.get("outdoor_c") is not None)
    raise ValueError("invalid boundary")

def merge_history(live,seed,key,recovered=(),shared_from=None):
    """Prefer complete recovery over partial seed, then reliable live; never mix rows."""
    if key not in {"slot_start_utc","hour_start_utc"}:raise ValueError("invalid boundary")
    out={aware(r[key]):dict(r) for r in seed}
    for r in recovered:
        t=aware(r[key])
        if t not in out or not reliable_history(out[t],key,shared_from):
            out[t]=dict(r)
    for r in live:
        t=aware(r[key])
        if t not in out or reliable_live(r,key,shared_from):
            out[t]=dict(r,source=LIVE_SOURCE)
    return [out[t] for t in sorted(out)]

def augment_room_history(rows,live,seed,backfill,key):
    """Fill only absent room values in returned copies, with per-channel provenance.
    Never change the authoritative row source, CO/CWU values or sample counts.
    Never manufacture a training row from temperature alone.
    """
    field="room" if key=="slot_start_utc" else "room_c"
    live_by={aware(r[key]):r for r in live}
    seed_by={aware(r[key]):r for r in seed}
    recovered={aware(r["period_start_utc"]):r for r in backfill}
    result=[]
    for row in rows:
        t=aware(row[key]);r=dict(row)
        if room_value(r.get(field)) is not None:
            r["room_source"]=r.get("source",LIVE_SOURCE)
        else:
            for candidate,source,f in ((live_by.get(t,{}),LIVE_SOURCE,field),
                    (seed_by.get(t,{}),seed_by.get(t,{}).get("source"),field),
                    (recovered.get(t,{}),recovered.get(t,{}).get("source"),"room_c")):
                v=room_value(candidate.get(f))
                if v is not None:
                    r[field]=v;r["room_source"]=source;break
            else:
                r[field]=None;r["room_source"]=None
        result.append(r)
    return result

class RecoverySchemaMissing(RuntimeError):
    """The append-only Recorder recovery tables are not installed."""


class Store:
    def __init__(self,config,room_entity=None,shared_from=None,outdoor_entity=None):
        self.config=config
        if room_entity is not None and (not ENTITY_PATTERN.fullmatch(room_entity) or not room_entity.startswith("sensor.")):
            raise ValueError("invalid room entity")
        self.room_entity=room_entity
        self.shared_from=shared_from
        self.outdoor_entity=outdoor_entity
        if shared_from is not None and (room_entity is None or not isinstance(outdoor_entity,str)
                or not ENTITY_PATTERN.fullmatch(outdoor_entity) or not outdoor_entity.startswith("sensor.")
                or room_entity==outdoor_entity):
            raise ValueError("two distinct shared temperature sensors required")
        self.temperature_status="WAITING" if shared_from is not None else "LEGACY"
        self._shared_refresh_at=None
        self.core_status="NOT_CHECKED" if config.calendar else "DISABLED"
    @contextmanager
    def connection(self):
        import pymysql
        from pymysql.cursors import DictCursor
        c=self.config
        conn=pymysql.connect(host=c.host,port=c.port,user=c.user,password=c.password,
                             database=c.database,charset="utf8mb4",cursorclass=DictCursor,
                             autocommit=False,connect_timeout=5,read_timeout=15,write_timeout=15)
        try:
            with conn.cursor() as cur:cur.execute("SET time_zone='+00:00'")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:conn.close()

    def check_schema(self):
        """Version and column contract; no auto-create or upgrade."""
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT schema_version FROM "+PREFIX+"schema WHERE id=1")
            data=cur.fetchone()
            if not data or data["schema_version"]!=2:
                raise ValueError("HP schema not initialized or incompatible")
            for table,cols in FIELDS.items():
                cur.execute("SELECT "+",".join("`"+c+"`" for c in cols)+" FROM "+PREFIX+table+" LIMIT 0")
        return True

    def add_sample(self,row):
        with self.connection() as conn,conn.cursor() as cur:
            _insert(cur,"samples",row,immutable=True)
            return cur.rowcount

    def reconcile_archived_samples(self,archived):
        """Restore retained /data samples absent from a rolled-back DB backup.

        One bounded SELECT checks the archive range; only missing rows are
        inserted with the existing immutable INSERT-only contract.
        """
        rows=list(archived)
        if not rows:return 0
        rows.sort(key=lambda item:item[0])
        start=rows[0][0];end=rows[-1][0]+MINUTE
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT minute_start_utc FROM "+PREFIX+"samples WHERE minute_start_utc >=%s AND minute_start_utc <%s",
                        (sqltime(start),sqltime(end)))
            present={aware(r["minute_start_utc"]) for r in cur.fetchall()}
            restored=0
            for minute,row in rows:
                if minute in present:continue
                _insert(cur,"samples",row,immutable=True)
                restored+=cur.rowcount
        return restored

    def continuity(self,now):
        """Read only committed live samples; one-minute grace for an in-flight write.

        The preceding 60 settled minutes exclude the current and immediately
        preceding minute. History imports are intentionally not counted.
        """
        end=minute_at(now)-MINUTE
        start=end-timedelta(hours=1)
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n,COALESCE(SUM(electric IS NULL),0) AS invalid_co "
                        "FROM "+PREFIX+"samples WHERE minute_start_utc >=%s AND minute_start_utc <%s",
                        (sqltime(start),sqltime(end)))
            counts=cur.fetchone()
            cur.execute("SELECT MAX(minute_start_utc) AS latest FROM "+PREFIX+"samples WHERE minute_start_utc <%s",
                        (sqltime(minute_at(now)+MINUTE),))
            latest=cur.fetchone()["latest"]
        n=int(counts["n"])
        return dict(window_start_utc=start,window_end_utc=end,expected_minutes=60,
                    written_minutes=n,missing_minutes=60-n,invalid_co_minutes=int(counts["invalid_co"]),
                    latest_minute_utc=latest)

    def _calendar(self,cur,start):
        if not self.config.calendar:return None
        try:
            cur.execute("SELECT slot_id FROM ems_gpt_core_slot_calendar WHERE slot_start_utc=%s",(sqltime(start),))
            row=cur.fetchone()
            self.core_status="LINKED" if row else "CALENDAR_SLOT_MISSING"
            return row["slot_id"] if row else None
        except Exception as exc:
            # Expected permission/missing table failures do not block collection.
            # Other database faults (lost connection etc.) must fail transaction.
            code=exc.args[0] if exc.args else None
            if code not in (1142,1146,1054,1044):
                raise
            self.core_status="CALENDAR_UNAVAILABLE"
            return None

    def _shared_rows(self,cur,start,end):
        """Core is the sole writer; missing permission is visible, not a CO fault."""
        if self.shared_from is None or aware(end)<=self.shared_from:
            return {}
        start=max(aware(start),self.shared_from)
        try:
            cur.execute("SELECT entity_id,slot_start_utc,temperature_c,recorded_at_utc,source FROM "+TEMPERATURE_TABLE+
                        " WHERE entity_id IN (%s,%s) AND source IN (%s,'NEIGHBOR_MEAN_15M_V1') AND slot_start_utc >=%s AND slot_start_utc <%s",
                        (self.room_entity,self.outdoor_entity,TEMPERATURE_SOURCE,sqltime(start),sqltime(end)))
            rows=cur.fetchall()
        except Exception as exc:
            if not exc.args or exc.args[0] not in ROOM_SCHEMA_ERRORS+(1054,):raise
            self.temperature_status="UNAVAILABLE"
            return {}
        result={}
        for r in rows:
            key="room" if r["entity_id"]==self.room_entity else "outdoor" if r["entity_id"]==self.outdoor_entity else None
            if key is None:continue
            t=aware(r["slot_start_utc"]);published=aware(r["recorded_at_utc"])
            value=temperature_value(r["temperature_c"],key)
            if value is not None and t==quarter_at(t) and start<=t<aware(end) and published>=t+SLOT:
                source=r.get("source",TEMPERATURE_SOURCE)
                if source in (TEMPERATURE_SOURCE,ESTIMATED_SOURCE):
                    result.setdefault(t,{})[key]=(value,published,source)
        self.temperature_status="AVAILABLE"
        return result

    def temperature_view(self,now,timezone_name):
        return read_temperature_view(self.connection,self.shared_from,
                                     {"room":self.room_entity,"outdoor":self.outdoor_entity},now,timezone_name)

    def shared_recovery_counts(self,now,*,recorded_before=None):
        """Counts only late arrivals, not ordinary quarter publication."""
        if self.shared_from is None or aware(now)<self.shared_from:return None
        before=" AND recorded_at_utc <%s" if recorded_before is not None else ""
        params=(self.room_entity,self.outdoor_entity,TEMPERATURE_SOURCE,
                sqltime(self.shared_from),sqltime(quarter_at(now)))
        if recorded_before is not None:
            params+=(sqltime(recorded_before),)
        with self.connection() as conn,conn.cursor() as cur:
            try:
                cur.execute("SELECT entity_id,COUNT(*) n FROM "+TEMPERATURE_TABLE+
                            " WHERE entity_id IN (%s,%s) AND source IN (%s,'NEIGHBOR_MEAN_15M_V1') AND slot_start_utc >=%s AND slot_start_utc <%s"
                            " AND recorded_at_utc > DATE_ADD(slot_start_utc,INTERVAL 30 MINUTE)"
                            +before+" GROUP BY entity_id",params)
                counts={r["entity_id"]:int(r["n"]) for r in cur.fetchall()}
            except Exception as exc:
                if not exc.args or exc.args[0] not in ROOM_SCHEMA_ERRORS+(1054,):raise
                self.temperature_status="UNAVAILABLE"
                return None
        return {k:counts.get(eid,0) for k,eid in (("room",self.room_entity),("outdoor",self.outdoor_entity))}

    def _refresh_shared_slots(self,cur,now,tz,last_hour,last_day):
        """Late Core recovery fills only missing fields of derived HP rollups."""
        if self.shared_from is None or aware(now)<self.shared_from:return
        start=max(self.shared_from,quarter_at(now)-timedelta(days=7))
        data=self._shared_rows(cur,start,quarter_at(now))
        if not data:return
        cur.execute("SELECT slot_start_utc,room,outdoor FROM "+PREFIX+"slot_15 WHERE slot_start_utc >=%s AND slot_start_utc <%s AND (room IS NULL OR outdoor IS NULL)",
                    (sqltime(start),sqltime(quarter_at(now))))
        for row in cur.fetchall():
            t=aware(row["slot_start_utc"]);evidence=data.get(t,{})
            values={k:evidence[k][0] for k in ("room","outdoor") if row[k] is None and k in evidence}
            if not values:continue
            # Fixed columns, only fill NULLs; no mutation of original technical evidence.
            cur.execute("UPDATE "+PREFIX+"slot_15 SET room=COALESCE(room,%s),outdoor=COALESCE(outdoor,%s) WHERE slot_start_utc=%s",
                        (values.get("room"),values.get("outdoor"),sqltime(t)))
            last_hour.add(hour_at(t));last_day.add(t.astimezone(tz).date())

    def materialize(self,now,tz,*,limit=96,finalized_through=None):
        """Process closed slots only, bounded catch-up; restart-safe idempotency."""
        if not 1<=limit<=96:raise ValueError("catchup limit")
        cutoff=quarter_at(now)
        if finalized_through is not None:
            cutoff=min(cutoff,quarter_at(finalized_through))
        last_hour=set();last_day=set();processed=0
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT MAX(slot_start_utc) latest FROM "+PREFIX+"slot_15")
            latest=cur.fetchone()["latest"]
            if latest is None:
                cur.execute("SELECT MIN(minute_start_utc) first FROM "+PREFIX+"samples")
                first=cur.fetchone()["first"]
                if first is None:return {"processed":0,"caught_up":True}
                start=quarter_at(first)
            else:
                start=aware(latest)+SLOT
            while start<cutoff and processed<limit:
                cur.execute("SELECT * FROM "+PREFIX+"samples WHERE minute_start_utc >= %s AND minute_start_utc < %s ORDER BY minute_start_utc",
                            (sqltime(start),sqltime(start+SLOT)))
                rows=cur.fetchall()
                linked=self._calendar(cur,start)
                shared=temperature_active(start,self.shared_from)
                data=self._shared_rows(cur,start,start+SLOT).get(start,{}) if shared else {}
                slot=aggregate_slot(rows,start,linked,shared=shared,temperatures={k:v[0] for k,v in data.items()})
                _insert(cur,"slot_15",{**slot,"updated_at_utc":aware(now)},upsert=True)
                last_hour.add(hour_at(start));last_day.add(start.astimezone(tz).date())
                processed+=1;start+=SLOT
            refresh=self.shared_from is not None and (self._shared_refresh_at is None or aware(now)-self._shared_refresh_at>=timedelta(minutes=5))
            if refresh:self._refresh_shared_slots(cur,now,tz,last_hour,last_day)
            for hour in sorted(last_hour):
                cur.execute("SELECT * FROM "+PREFIX+"slot_15 WHERE slot_start_utc >=%s AND slot_start_utc <%s ORDER BY slot_start_utc",
                            (sqltime(hour),sqltime(hour+HOUR)))
                r=summarize(cur.fetchall(),4)
                _insert(cur,"hourly",{"hour_start_utc":hour,**r,"updated_at_utc":aware(now)},upsert=True)
            for day in sorted(last_day):
                a,b=day_bounds(day,tz);expected=int((b-a)/SLOT)
                cur.execute("SELECT * FROM "+PREFIX+"slot_15 WHERE slot_start_utc >=%s AND slot_start_utc <%s ORDER BY slot_start_utc",
                            (sqltime(a),sqltime(b)))
                r=summarize(cur.fetchall(),expected)
                _insert(cur,"daily",{"local_day":day,"day_start_utc":a,"day_end_utc":b,**r,
                                     "updated_at_utc":aware(now)},upsert=True)
        if refresh:self._shared_refresh_at=aware(now)
        return {"processed":processed,"caught_up":start>=cutoff}

    def _history(self,cur,table,key,start,end,source,*,count=False):
        # Optional additive tables: schema v1 collectors remain usable without
        # them. Never swallow transport or other unexpected DB faults.
        if (table,key,source) not in {
            ("history_15","slot_start_utc",QUARTER_SOURCE),
            ("history_15","slot_start_utc",FLAG_BRIDGED_SOURCE),
            ("history_15","slot_start_utc",QUARTER_SOURCES),
            ("history_hourly","hour_start_utc",HOUR_SOURCE),
            ("history_15_recovery","slot_start_utc",QUARTER_SOURCE),
            ("history_15_recovery","slot_start_utc",FLAG_BRIDGED_SOURCE),
            ("history_15_recovery","slot_start_utc",QUARTER_SOURCES),
            ("history_hourly_recovery","hour_start_utc",HOUR_SOURCE),
        }:raise ValueError("invalid history SQL target")
        sources=source if isinstance(source,tuple) else (source,)
        try:
            cur.execute(("SELECT COUNT(*) AS n FROM " if count else "SELECT * FROM ")+PREFIX+table+" WHERE "+key+" >=%s AND "+key+
                        " <%s AND source IN ("+",".join(["%s"]*len(sources))+")"+("" if count else " ORDER BY "+key),
                        (sqltime(start),sqltime(end),*sources))
            return int(cur.fetchone()["n"]) if count else list(cur.fetchall())
        except Exception as exc:
            if not exc.args or exc.args[0] not in (1142,1146,1044):raise
            return 0 if count else []

    def _quarter_sources(self,cur,start,end):
        """Strict evidence for closed HP quarters; raw minutes are never synthesized."""
        args=(sqltime(start),sqltime(end));sources={}
        key="slot_start_utc"
        for table,source,valid in (
            ("history_15","seed",reliable_history),
            ("history_15_recovery","recovered",reliable_history),
            ("slot_15","live",reliable_live)):
            try:
                cur.execute("SELECT * FROM "+PREFIX+table+" WHERE "+key+" >=%s AND "+key+" <%s",args)
            except Exception as exc:
                if table=="history_15_recovery" and exc.args and exc.args[0]==1146:
                    raise RecoverySchemaMissing("Recorder recovery tables are not installed") from exc
                raise
            for row in cur.fetchall():
                t=aware(row[key])
                if (start<=t<end and valid(row,key,self.shared_from)
                        and (source=="live" or row.get("source") in QUARTER_SOURCES)):
                    # Prefer valid live over any import, complete seed over recovered.
                    if source=="live" or t not in sources:sources[t]=source
        return sources

    def recovery_quarter_targets(self,start,end):
        if start!=quarter_at(start) or end!=quarter_at(end) or not timedelta(0)<end-start<=HOUR:
            raise ValueError("recent recovery range")
        with self.connection() as conn,conn.cursor() as cur:
            sources=self._quarter_sources(cur,start,end)
        return {start+i*SLOT for i in range((end-start)//SLOT) if start+i*SLOT not in sources}

    def gap_coverage(self,continuity,now,finalized_minute):
        """Qualify the exact affected raw minutes without counting imports as live.
        Only HP-channel aggregates are certified here; shared temperatures and
        longer training coverage have their own diagnostics.
        """
        start=aware(continuity["window_start_utc"]);end=aware(continuity["window_end_utc"])
        if start!=minute_at(start) or end-start!=HOUR:raise ValueError("continuity window")
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT minute_start_utc,electric FROM "+PREFIX+"samples WHERE minute_start_utc >=%s AND minute_start_utc <%s",
                        (sqltime(start),sqltime(end)))
            good={aware(r["minute_start_utc"]) for r in cur.fetchall() if r["electric"] is not None}
            affected={quarter_at(start+i*MINUTE) for i in range(60) if start+i*MINUTE not in good}
            if not affected:return {"status":"CHANGED","affected":0}
            closed=quarter_at(min(now-timedelta(minutes=5),aware(finalized_minute)+MINUTE)) if finalized_minute else min(affected)
            eligible={t for t in affected if t<closed}
            sources=self._quarter_sources(cur,min(eligible),max(eligible)+SLOT) if eligible else {}
        counts={k:sum(sources.get(t)==k for t in eligible) for k in ("live","seed","recovered")}
        missing=sum(t not in sources for t in eligible);pending=len(affected-eligible)
        return dict(status="MISSING" if missing else "PENDING" if pending else "COVERED",
                    affected=len(affected),missing=missing,pending=pending,**counts)

    def recovery_targets(self,start,end):
        """Strict SQL read, bounded by UTC hours. Existing seeds are immutable."""
        if start!=hour_at(start) or end!=hour_at(end) or not timedelta(0)<end-start<=timedelta(days=7):
            raise ValueError("recovery range")
        result={}
        with self.connection() as conn,conn.cursor() as cur:
            for live,history,recovery,key,step in (
                ("slot_15","history_15","history_15_recovery","slot_start_utc",SLOT),
                ("hourly","history_hourly","history_hourly_recovery","hour_start_utc",HOUR)):
                args=(sqltime(start),sqltime(end))
                cur.execute("SELECT * FROM "+PREFIX+live+" WHERE "+key+" >=%s AND "+key+" <%s",args)
                covered={aware(r[key]) for r in cur.fetchall() if reliable_live(r,key,self.shared_from)}
                # A partial seed does not cover a window: immutable base rows stay untouched.
                cur.execute("SELECT * FROM "+PREFIX+history+" WHERE "+key+" >=%s AND "+key+" <%s",args)
                covered.update(aware(r[key]) for r in cur.fetchall() if reliable_history(r,key,self.shared_from))
                try:
                    cur.execute("SELECT * FROM "+PREFIX+recovery+" WHERE "+key+" >=%s AND "+key+" <%s",args)
                except Exception as exc:
                    if exc.args and exc.args[0]==1146:
                        raise RecoverySchemaMissing("Recorder recovery tables are not installed") from exc
                    raise
                covered.update(aware(r[key]) for r in cur.fetchall() if reliable_history(r,key,self.shared_from))
                t=start
                while t<end:
                    if t not in covered:
                        result.setdefault(hour_at(t),{"quarters":set(),"hour":False})
                        if step==SLOT:result[hour_at(t)]["quarters"].add(t)
                        else:result[t]["hour"]=True
                    t+=step
        return result

    def insert_recovered_history(self,quarters,hours):
        """Append only; duplicate PRIMARY KEY is success without UPDATE privilege."""
        import pymysql
        qcols=("slot_start_utc",*UNITS,"signed_water_proxy_kw","mode","source","imported_at_utc")
        hcols=("hour_start_utc",*HOUR_FIELDS.values(),"source","imported_at_utc")
        if len(quarters)>4 or len(hours)>1:raise ValueError("one hour per transaction")
        counts=[0,0];committed_quarters=[]
        with self.connection() as conn,conn.cursor() as cur:
            for i,(table,cols,rows,source,align) in enumerate((
                ("history_15_recovery",qcols,quarters,QUARTER_SOURCES,quarter_at),
                ("history_hourly_recovery",hcols,hours,(HOUR_SOURCE,),hour_at))):
                for row in rows:
                    if set(row)!=set(cols) or row["source"] not in source or row[cols[0]]!=align(row[cols[0]]):
                        raise ValueError("invalid recovered row")
                    shared=temperature_active(row[cols[0]],self.shared_from)
                    channels=HP_CHANNELS-{"outdoor"} if shared else HP_CHANNELS
                    if shared and any(row[k] is not None for k in (("room","outdoor") if i==0 else ("room_c","outdoor_c"))):
                        raise ValueError("shared temperature must come from Core")
                    if i==0 and (row["mode"] not in MODES-{"UNKNOWN"} or any(row[k] is None for k in channels)):
                        raise ValueError("incomplete quarter")
                    if i==1 and not reliable_live(row,"hour_start_utc",self.shared_from):raise ValueError("incomplete hour")
                    sql="INSERT INTO "+PREFIX+table+" ("+",".join("`"+k+"`" for k in cols)+") VALUES ("+",".join(["%s"]*len(cols))+")"
                    try:
                        cur.execute(sql,tuple(_value(row[k]) for k in cols))
                    except pymysql.err.IntegrityError as exc:
                        if not exc.args or exc.args[0]!=1062:raise
                    else:
                        counts[i]+=cur.rowcount
                        if i==0 and cur.rowcount==1:committed_quarters.append((row["slot_start_utc"],row["source"]))
        # The context manager has committed; duplicates and rollbacks never claim
        # a new recovery. UTC slot identity and allowlisted provenance only.
        for slot,source in committed_quarters:
            LOG.info("HP Recorder quarter recovered slot_utc=%s source=%s",slot.isoformat(),source)
        return {"quarters":counts[0],"hours":counts[1]}

    def _room_history(self,cur,start,end,period,*,strict=False):
        if period not in ROOM_SOURCES:raise ValueError("invalid room period")
        if self.room_entity is None:
            if strict:raise ValueError("missing room entity")
            return None
        try:
            cur.execute("SELECT period_start_utc,room_c,source FROM "+PREFIX+
                        "room_history WHERE entity_id=%s AND period_minutes=%s AND period_start_utc >=%s AND period_start_utc <%s AND source IN (%s,%s) ORDER BY period_start_utc",
                        (self.room_entity,period,sqltime(start),sqltime(end),ROOM_SOURCES[period],ROOM_HELD_SOURCE))
            return list(cur.fetchall())
        except Exception as exc:
            if strict or not exc.args or exc.args[0] not in ROOM_SCHEMA_ERRORS:raise
            return None

    def _room_originals(self,cur,start,end,period):
        if period==15:
            live,seed,key,field,sources="slot_15","history_15","slot_start_utc","room",QUARTER_SOURCES
        elif period==60:
            live,seed,key,field,sources="hourly","history_hourly","hour_start_utc","room_c",(HOUR_SOURCE,)
        else:raise ValueError("invalid room period")
        args=(sqltime(start),sqltime(end))
        cur.execute("SELECT "+key+","+field+" FROM "+PREFIX+live+" WHERE "+key+" >=%s AND "+key+" <%s",args)
        a={aware(r[key]) for r in cur.fetchall() if room_value(r[field]) is not None}
        try:
            cur.execute("SELECT "+key+","+field+" FROM "+PREFIX+seed+" WHERE "+key+" >=%s AND "+key+" <%s AND source IN ("+",".join(["%s"]*len(sources))+")",(*args,*sources))
            b={aware(r[key]) for r in cur.fetchall() if room_value(r[field]) is not None}
        except Exception as exc:
            if not exc.args or exc.args[0] not in ROOM_SCHEMA_ERRORS:raise
            b=set()
        return a,b

    def room_recovery_targets(self,start,end):
        """Independent room-only gaps; complete HP rows do not hide missing room."""
        if start!=hour_at(start) or end!=hour_at(end) or not timedelta(0)<end-start<=timedelta(days=7):
            raise ValueError("room recovery range")
        result={}
        with self.connection() as conn,conn.cursor() as cur:
            for period in (15,60):
                backfill=self._room_history(cur,start,end,period,strict=True)
                live,seed=self._room_originals(cur,start,end,period)
                covered=live|seed|{aware(r["period_start_utc"]) for r in backfill if room_value(r["room_c"]) is not None}
                t=start
                while t<end:
                    if t not in covered:
                        target=result.setdefault(hour_at(t),{"quarters":set(),"hour":False})
                        if period==15:target["quarters"].add(t)
                        else:target["hour"]=True
                    t+=timedelta(minutes=period)
        return result

    def insert_room_history(self,rows):
        """Append only, scoped to configured room entity; duplicates are immutable."""
        import pymysql
        if len(rows)>5 or self.room_entity is None:raise ValueError("room recovery batch")
        counts={"quarters":0,"hours":0}
        with self.connection() as conn,conn.cursor() as cur:
            for row in rows:
                period=row.get("period_minutes")
                if (set(row)!=set(ROOM_COLS) or row["entity_id"]!=self.room_entity or
                    type(period) is not int or period not in ROOM_SOURCES or row["source"] not in (ROOM_SOURCES[period],ROOM_HELD_SOURCE) or
                    room_value(row["room_c"]) is None):raise ValueError("invalid room recovery row")
                t=aware(row["period_start_utc"])
                if t!=(quarter_at(t) if period==15 else hour_at(t)) or t+timedelta(minutes=period)>aware(row["imported_at_utc"]):
                    raise ValueError("room recovery interval")
                try:
                    cur.execute("INSERT INTO "+PREFIX+"room_history ("+",".join(ROOM_COLS)+") VALUES ("+
                                ",".join(["%s"]*len(ROOM_COLS))+")",tuple(_value(row[k]) for k in ROOM_COLS))
                except pymysql.err.IntegrityError as exc:
                    if not exc.args or exc.args[0]!=1062:raise
                else:counts["quarters" if period==15 else "hours"]+=cur.rowcount
        return counts

    def _room_coverage(self,cur,now):
        """Same 24-hour window as shared temperature view; historical sources distinct."""
        if self.room_entity is None:return None
        from .temperature_view import GRACE
        end=quarter_at(aware(now)-GRACE);start=end-timedelta(hours=24)
        live,seed=self._room_originals(cur,start,end,15)
        history=self._room_history(cur,start,end,15)
        recovered={aware(r["period_start_utc"]) for r in history or [] if room_value(r["room_c"]) is not None}
        held={aware(r["period_start_utc"]) for r in history or [] if r["source"]==ROOM_HELD_SOURCE and room_value(r["room_c"]) is not None}-(live|seed)
        recorder=(seed|recovered)-live-held
        shared=set();outdoor=set()
        if self.shared_from is not None:
            live={t for t in live if t<self.shared_from}
            recorder={t for t in recorder if t<self.shared_from}
            held={t for t in held if t<self.shared_from}
            canonical=self._shared_rows(cur,start,end)
            shared={t for t,v in canonical.items() if "room" in v}
            outdoor={t for t,v in canonical.items() if "outdoor" in v}
        covered=live|recorder|held|shared
        return dict(start_utc=start,end_utc=end,expected_quarters=96,live_quarters=len(live),
                    recorder_quarters=len(recorder),held_quarters=len(held),available_quarters=len(covered),
                    missing_quarters=96-len(covered),schema_available=history is not None,
                    shared_quarters=len(shared),shared_outdoor_quarters=len(outdoor),shared_status=self.temperature_status)

    def quarters(self,end,days,*,historical_temperature=False):
        if not 1<=days<=90:raise ValueError("history range")
        start=aware(end)-timedelta(days=days)
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT * FROM "+PREFIX+"slot_15 WHERE slot_start_utc >=%s AND slot_start_utc <%s ORDER BY slot_start_utc",
                        (sqltime(start),sqltime(end)))
            live=list(cur.fetchall())
            seed=self._history(cur,"history_15","slot_start_utc",start,end,QUARTER_SOURCES)
            recovered=self._history(cur,"history_15_recovery","slot_start_utc",start,end,QUARTER_SOURCES)
            merged=merge_history(live,seed,"slot_start_utc",recovered,self.shared_from)
            if self.room_entity is None:return merged
            backfill=self._room_history(cur,start,end,15) or []
            merged=augment_room_history(merged,live,seed,backfill,"slot_start_utc")
            if self.shared_from is not None:
                if historical_temperature:
                    from .causal_history import thermal_temperature_rows
                    mappings,canonical,status=self._temperature_registry(cur,start,end)
                    mapped=thermal_temperature_rows(merged,mappings,canonical,self.shared_from)
                    merged=overlay_quarters(merged,mapped,self.shared_from)
                    for row in merged:
                        t=aware(row["slot_start_utc"])
                        if t>=self.shared_from:
                            evidence=mapped.get(t,{})
                            row["thermal_temperature_mapping_status"]=("NO_MAPPED_MEASUREMENTS" if status=="AVAILABLE" else status) if not evidence else "MAPPED"
                            for k in ("room","outdoor"):
                                rec=evidence.get(k)
                                row[k+"_entity_id"]=rec[3] if rec else None
                else:merged=overlay_quarters(merged,self._shared_rows(cur,start,end),self.shared_from)
            return merged

    def causal_forecast_history(self,end,days):
        """Read all versions once; resolve historical inputs as of each decision."""
        from .causal_history import CausalHistory
        if not 1<=days<=90:raise ValueError("history range")
        start=aware(end)-timedelta(days=days)
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT * FROM "+PREFIX+"slot_15 WHERE slot_start_utc >=%s AND slot_start_utc <%s ORDER BY slot_start_utc",(sqltime(start),sqltime(end)))
            live=list(cur.fetchall())
            seed=self._history(cur,"history_15","slot_start_utc",start,end,QUARTER_SOURCES)
            recovered=self._history(cur,"history_15_recovery","slot_start_utc",start,end,QUARTER_SOURCES)
            mappings,canonical,status=self._temperature_registry(cur,start,end)
            current=(self.room_entity,self.outdoor_entity)
            return CausalHistory(live,seed,recovered,canonical,mappings,self.shared_from,current,mapping_status=status)

    def _temperature_registry(self,cur,start,end):
        """One shared read path for causal forecasting and retrospective thermal calibration."""
        from .causal_history import MAPPING_TABLE, parse_mappings
        mappings=[];canonical={};status="LEGACY"
        current=(self.room_entity,self.outdoor_entity)
        if self.shared_from is not None:
            try:
                cur.execute("SELECT effective_from_utc,effective_until_utc,room_entity_id,outdoor_entity_id,recorded_at_utc,source,evidence FROM "+MAPPING_TABLE+
                            " WHERE effective_from_utc<%s ORDER BY effective_from_utc",(sqltime(aware(end)+SLOT),))
                mappings=parse_mappings(cur.fetchall())
                status="AVAILABLE" if mappings else "EMPTY"
            except ValueError:
                status="INVALID"
            except Exception as exc:
                if not exc.args or exc.args[0] not in ROOM_SCHEMA_ERRORS+(1054,):raise
                status="UNAVAILABLE"
            ids=sorted(set(current)|{eid for m in mappings for eid in (m.room,m.outdoor)})
            marks=",".join(["%s"]*len(ids))
            try:
                cur.execute("SELECT entity_id,slot_start_utc,temperature_c,recorded_at_utc,source FROM "+TEMPERATURE_TABLE+
                            " WHERE entity_id IN ("+marks+") AND source IN (%s,%s) AND slot_start_utc >=%s AND slot_start_utc <%s",
                            (*ids,TEMPERATURE_SOURCE,ESTIMATED_SOURCE,sqltime(max(start,self.shared_from)),sqltime(end)))
                for r in cur.fetchall():
                    t=aware(r["slot_start_utc"]);published=aware(r["recorded_at_utc"])
                    value=temperature_value(r["temperature_c"],"outdoor")
                    if (r["entity_id"] in ids and value is not None and t==quarter_at(t)
                        and max(start,self.shared_from)<=t<aware(end) and published>=t+SLOT
                        and r["source"] in (TEMPERATURE_SOURCE,ESTIMATED_SOURCE)):
                        canonical.setdefault(r["entity_id"],{})[t]=(value,published,r["source"])
            except Exception as exc:
                if not exc.args or exc.args[0] not in ROOM_SCHEMA_ERRORS+(1054,):raise
                status="TEMPERATURE_UNAVAILABLE"
        return mappings,canonical,status

    def forecast_quarters(self,end,days):
        """Read the three original sources without room/physical quality gating."""
        if not 1<=days<=90:raise ValueError("history range")
        start=aware(end)-timedelta(days=days)
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT * FROM "+PREFIX+"slot_15 WHERE slot_start_utc >=%s AND slot_start_utc <%s ORDER BY slot_start_utc",
                        (sqltime(start),sqltime(end)))
            live=list(cur.fetchall())
            seed=self._history(cur,"history_15","slot_start_utc",start,end,QUARTER_SOURCES)
            recovered=self._history(cur,"history_15_recovery","slot_start_utc",start,end,QUARTER_SOURCES)
            if self.shared_from is not None:
                canonical=self._shared_rows(cur,start,end)
                live,seed,recovered=(overlay_quarters(rows,canonical,self.shared_from) for rows in (live,seed,recovered))
            return select_rows(live,seed,recovered)

    def operation_rows(self,end,*,days=7):
        """Read independent channel sources without CO/temperature selection."""
        if not 7<=days<=31:raise ValueError("operation range")
        start=aware(end)-timedelta(days=days)
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT * FROM "+PREFIX+"slot_15 WHERE slot_start_utc >=%s AND slot_start_utc <%s ORDER BY slot_start_utc",(sqltime(start),sqltime(end)))
            live=list(cur.fetchall())
            seed=self._history(cur,"history_15","slot_start_utc",start,end,QUARTER_SOURCES)
            recovered=self._history(cur,"history_15_recovery","slot_start_utc",start,end,QUARTER_SOURCES)
            return live,seed,recovered

    def hourly(self,end,hours):
        if not 1<=hours<=2160:raise ValueError("history range")
        start=aware(end)-timedelta(hours=hours)
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT * FROM "+PREFIX+"hourly WHERE hour_start_utc >=%s AND hour_start_utc <%s ORDER BY hour_start_utc",
                        (sqltime(start),sqltime(end)))
            live=list(cur.fetchall())
            seed=self._history(cur,"history_hourly","hour_start_utc",start,end,HOUR_SOURCE)
            recovered=self._history(cur,"history_hourly_recovery","hour_start_utc",start,end,HOUR_SOURCE)
            merged=merge_history(live,seed,"hour_start_utc",recovered,self.shared_from)
            # The monitor must not lose an independently complete CWU/defrost
            # channel because the CO-oriented row selector preferred history.
            by_hour={aware(r["hour_start_utc"]):r for r in live}
            for r in merged:
                measured=by_hour.get(aware(r["hour_start_utc"]),{})
                for key in ("dhw_electric_kwh","defrost_sample_minutes"):
                    if r.get(key) is None and measured.get(key) is not None:
                        r[key]=measured[key]
                        r[key+"_source"]=LIVE_SOURCE
            if self.room_entity is None:return merged
            backfill=self._room_history(cur,start,end,60) or []
            merged=augment_room_history(merged,live,seed,backfill,"hour_start_utc")
            if self.shared_from is not None:merged=overlay_hours(merged,self._shared_rows(cur,start,end),self.shared_from)
            return merged

    def seed_counts(self,end,days):
        """Count distinct Recorder history boundaries across seed and recovery stores."""
        start=aware(end)-timedelta(days=days)
        with self.connection() as conn,conn.cursor() as cur:
            qkey="slot_start_utc";hkey="hour_start_utc"
            quarters=self._history(cur,"history_15",qkey,start,quarter_at(end),QUARTER_SOURCES)
            quarters+=self._history(cur,"history_15_recovery",qkey,start,quarter_at(end),QUARTER_SOURCES)
            hours=self._history(cur,"history_hourly",hkey,start,hour_at(end),HOUR_SOURCE)
            hours+=self._history(cur,"history_hourly_recovery",hkey,start,hour_at(end),HOUR_SOURCE)
            return dict(quarters=len({aware(r[qkey]) for r in quarters}),
                        hours=len({aware(r[hkey]) for r in hours}))

    def latest_run(self):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT * FROM "+PREFIX+"runs ORDER BY finished_at_utc DESC,run_id DESC LIMIT 1")
            return cur.fetchone()

    def record_learning(self,report,started,finished,history_start,history_end):
        """Atomic append of run and accepted research model. A failed gate
        never replaces or deletes the previous accepted model."""
        run_id=str(uuid.uuid4());hybrid=report.get("hybrid",{})
        model=hybrid.get("model_parameters")
        if model is not None:
            from .hybrid import Hybrid
            Hybrid.from_dict(model) # fail closed before any SQL write
        row={"run_id":run_id,"started_at_utc":started,"finished_at_utc":finished,
             "status":report["status"],"history_start_utc":history_start,"history_end_utc":history_end,
             "training_slots":report.get("training_slots",0),
             "hybrid_status":hybrid.get("status","UNAVAILABLE"),
             "physical_status":report.get("physical_status","NOT_CALIBRATED"),
             "report_json":_json(report)}
        with self.connection() as conn,conn.cursor() as cur:
            _insert(cur,"runs",row)
            if model is not None:
                _insert(cur,"models",{"model_id":str(uuid.uuid4()),"run_id":run_id,
                    "model_kind":"HYBRID_CONDITIONAL","equipment_model":model["model"],
                    "trained_until_utc":aware(model["trained_until_utc"]),
                    "validated_through_utc":aware(model["validated_through_utc"]),
                    "created_at_utc":finished,"status":"RESEARCH_ACCEPTED","model_json":_json(model)})
        return run_id

    def latest_forecast_batch(self):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT * FROM "+PREFIX+"forecast_batches ORDER BY issued_at_utc DESC,(status='RESEARCH_COMPLETE') DESC,(status='RESEARCH_PARTIAL') DESC,training_examples DESC,forecast_id DESC LIMIT 1")
            return cur.fetchone()

    def record_forecast(self,report,origin):
        forecast_id=str(uuid.uuid4())
        steps=report.get("steps",[])
        if len(steps) not in (0,192):raise ValueError("invalid quarter-hour research horizon")
        if any(aware(s["start_utc"])!=aware(origin)+i*SLOT for i,s in enumerate(steps)):
            raise ValueError("forecast alignment")
        batch={"forecast_id":forecast_id,"issued_at_utc":origin,"model_kind":A_MODEL_KIND,
               "source":report.get("source","PAST_MEASUREMENTS_ONLY"),"status":report["status"],
               "training_examples":report.get("training_examples",0),"horizon_hours":48}
        with self.connection() as conn,conn.cursor() as cur:
            _insert(cur,"forecast_batches",batch)
            for s in steps:
                _insert(cur,"forecast_slots",{"forecast_id":forecast_id,"slot_start_utc":aware(s["start_utc"]),
                    "candidate_kwh":s["candidate_kwh"],"core_proxy_kwh":s["core_proxy_kwh"],
                    "persistence_kwh":s["persistence_24h_mean_kwh"]})
        return forecast_id

    def execution_forecast_slots(self,start,end):
        """One archived research prediction per target quarter; no recomputation.
        Only origins strictly before the target are eligible. An unavailable
        value in the chosen batch is not replaced by an older estimate.
        """
        start,end=aware(start),aware(end)
        if end-start!=timedelta(hours=168):raise ValueError("execution window")
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT slot_start_utc,candidate_kwh FROM (SELECT s.slot_start_utc,s.candidate_kwh,"
                        "ROW_NUMBER() OVER (PARTITION BY s.slot_start_utc ORDER BY b.issued_at_utc DESC,"
                        "(b.status='RESEARCH_COMPLETE') DESC,b.training_examples DESC,b.forecast_id DESC) AS rn "
                        "FROM "+PREFIX+"forecast_slots s JOIN "+PREFIX+"forecast_batches b ON b.forecast_id=s.forecast_id "
                        "WHERE s.slot_start_utc >=%s AND s.slot_start_utc <%s AND b.issued_at_utc >=%s "
                        "AND b.issued_at_utc <s.slot_start_utc AND s.slot_start_utc <b.issued_at_utc+INTERVAL 48 HOUR "
                        "AND b.model_kind=%s AND b.status IN ('RESEARCH_COMPLETE','RESEARCH_PARTIAL')) ranked "
                        "WHERE rn=1 ORDER BY slot_start_utc LIMIT 672",
                        (sqltime(start),sqltime(end),sqltime(start-timedelta(hours=48)),A_MODEL_KIND))
            return list(cur.fetchall())

    def forecast_view(self):
        batch=self.latest_forecast_batch()
        if not batch:return {"batch":None,"steps":[],"resolution_minutes":15}
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("SELECT slot_start_utc,candidate_kwh,core_proxy_kwh,persistence_kwh FROM "+PREFIX+
                        "forecast_slots WHERE forecast_id=%s ORDER BY slot_start_utc LIMIT 192",(batch["forecast_id"],))
            return {"batch":batch,"steps":list(cur.fetchall()),"resolution_minutes":15,"horizon_slots":192}

    def overview(self,tz,now):
        with self.connection() as conn,conn.cursor() as cur:
            # Explicit selected columns, no token/password/config exposed.
            cur.execute("SELECT minute_start_utc,captured_at_utc,"+",".join(NUMERIC)+",defrosting_state,numeric_present,quality_json FROM "+PREFIX+
                        "samples ORDER BY minute_start_utc DESC LIMIT 1")
            sample=cur.fetchone()
            if sample:
                sample["quality"]=_report_json(sample.pop("quality_json"))
            cur.execute("SELECT * FROM "+PREFIX+"slot_15 ORDER BY slot_start_utc DESC LIMIT 1")
            slot=cur.fetchone()
            local_day=aware(now).astimezone(tz).date()
            cur.execute("SELECT * FROM "+PREFIX+"daily WHERE local_day=%s",(local_day,))
            day=cur.fetchone()
            cur.execute("SELECT COUNT(*) n,COALESCE(SUM(sample_count=15),0) full_slots,COALESCE(SUM(core_slot_id IS NOT NULL),0) linked_slots FROM "+PREFIX+
                        "slot_15 WHERE slot_start_utc >= %s",(sqltime(aware(now)-timedelta(days=40)),))
            coverage=cur.fetchone()
            cur.execute("SELECT model_id,model_kind,equipment_model,trained_until_utc,validated_through_utc,created_at_utc,status FROM "+PREFIX+
                        "models ORDER BY created_at_utc DESC,model_id DESC LIMIT 1")
            model=cur.fetchone()
            cur.execute("SELECT run_id,status,finished_at_utc,training_slots,hybrid_status,physical_status,report_json FROM "+PREFIX+
                        "runs ORDER BY finished_at_utc DESC,run_id DESC LIMIT 1")
            run=cur.fetchone()
            if run:
                r=_report_json(run.pop("report_json"));h=r.get("hybrid",{})
                run["metrics"]={k:h.get(k) for k in ("coverage","common_test_points","hybrid","reference","empirical")}
                run["house_pilot"]=r.get("house_pilot",{})
                run["quality"]=r.get("quality",{})
                run["history_counts"]=r.get("history_counts",{})
                run["room_history_counts"]=r.get("room_history_counts",{})
                run["data_origin"]=r.get("data_origin")
            history_start=aware(now)-timedelta(days=40)
            quarter_rows=self._history(cur,"history_15","slot_start_utc",history_start,quarter_at(now),QUARTER_SOURCES)
            quarter_rows+=self._history(cur,"history_15_recovery","slot_start_utc",history_start,quarter_at(now),QUARTER_SOURCES)
            hour_rows=self._history(cur,"history_hourly","hour_start_utc",history_start,hour_at(now),HOUR_SOURCE)
            hour_rows+=self._history(cur,"history_hourly_recovery","hour_start_utc",history_start,hour_at(now),HOUR_SOURCE)
            seed=dict(quarters=len({aware(r["slot_start_utc"]) for r in quarter_rows}),
                      hours=len({aware(r["hour_start_utc"]) for r in hour_rows}))
            bridged_rows=self._history(cur,"history_15","slot_start_utc",history_start,quarter_at(now),FLAG_BRIDGED_SOURCE)
            bridged_rows+=self._history(cur,"history_15_recovery","slot_start_utc",history_start,quarter_at(now),FLAG_BRIDGED_SOURCE)
            bridged=len({aware(r["slot_start_utc"]) for r in bridged_rows})
            shared_latest={}
            if self.shared_from is not None:
                temperatures=self._shared_rows(cur,quarter_at(now)-timedelta(days=1),quarter_at(now))
                for key in ("room","outdoor"):
                    available=[(t,v[key]) for t,v in temperatures.items() if key in v]
                    if available:
                        t,record=max(available)
                        shared_latest[key]={"value":record[0],"slot_start_utc":t,"recorded_at_utc":record[1],"source":record[2] if len(record)>2 else TEMPERATURE_SOURCE}
            return {"shared_temperature_latest":shared_latest,"seed_history":seed,"flag_bridged_quarters_40d":bridged,"latest_sample":sample,"latest_slot":slot,"today":day,"coverage_40d":coverage,
                    "latest_model":model,"latest_run":run,"core_calendar":self.core_status,
                    "room_coverage":self._room_coverage(cur,now)}

