"""HASS app: read-only minute telemetry, SQL append/rollups and research-only UI."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import signal
import threading
import time
from urllib.parse import urlsplit, parse_qs
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo
from . import __version__
from .performance_monitor import PerformanceMonitor
from .learning_data import (get_states, decode_snapshot, validate_entities, aware,
                            minute_at, quarter_at, hour_at, UTC, MINUTE, SLOT, NUMERIC, FLAGS, HP_CHANNELS)
from .learning_store import DBConfig, Store
from .shared_temperature import activation as temperature_activation, active as temperature_active, CHANNELS as TEMPERATURE_CHANNELS
from .learning_spool import FileSpool, SpoolFull
from .learning_service import evaluate_learning,evaluate_quarterly
from .forecast_inputs import A_MODEL_KIND, inputs, context_gaps
from .recorder_recovery import RecoveryWorker,RoomRecoveryWorker,RecorderReader,request_json
from .model_shadow import ShadowWorker, ShadowStore
from .weather_shadow import WeatherSettings, WeatherStore, WeatherWorker, read_utc
from .thermal_worker import ThermalStore, RadiationWorker
from .multizone import ZoneSettings
from .multizone_worker import MultiZoneWorker
from .thermal_common import FireplaceSettings
from .garage_worker import GarageSettings, GarageStore, GarageReader, GarageClimateWorker
from .core_replay_archive import ReplayArchive, ReplayWorker
from .core_trace_audit import AuditWorker
from .core_economic_replay import EconomicReplayWorker
from .core_settlement import SettlementWorker, SettlementStore
from .operation_power import OperationPower, OperationArchive, OperationRecovery
from .core_settlement_analysis import SettlementAnalysisStore, SettlementAnalysisWorker, INTERVAL as SETTLEMENT_ANALYSIS_INTERVAL
from .forecast_checkpoint import ForecastCheckpoint

EQUIPMENT="Inverter heat pump"
# Standard fixed ingress peer specified in public HA developer documentation.
# https://developers.home-assistant.io/docs/apps/presentation/#ingress
INGRESS_IP="172.30.32.2"
WEB=Path(__file__).with_name("webui")
LOG=logging.getLogger("ems-gpt-hp")
OPTIONS_PATH="/data/options.json"

def now():
    return datetime.now(UTC)

@dataclass(frozen=True)
class Options:
    database:DBConfig
    timezone:ZoneInfo
    history_days:int
    learning_interval_hours:int
    forecast_interval_hours:int
    entities:dict
    recorder_recovery_enabled:bool=True
    recorder_recovery_hours:int=168
    weather:WeatherSettings=WeatherSettings()
    core_replay_enabled:bool=False
    core_settlement_enabled:bool=False
    shared_temperature_from:datetime|None=None
    thermal_calibration_enabled:bool=False
    fireplace:FireplaceSettings=FireplaceSettings()
    garage:GarageSettings=GarageSettings()
    multizone:ZoneSettings=ZoneSettings()
    recorder_legacy_battery_mode:str="unknown"
    @classmethod
    def load(cls,raw):
        if raw.get("mode")!="learning":
            raise ValueError("only learning mode exists")
        def bounded_int(key,a,b):
            v=raw.get(key,168) if key=="recorder_recovery_hours" else raw[key]
            if isinstance(v,bool) or not isinstance(v,int) or not a<=v<=b:
                raise ValueError("invalid bounded integer option")
            return v
        cal=raw.get("core_calendar_enabled")
        if type(cal) is not bool:raise ValueError("calendar flag must be boolean")
        recovery=raw.get("recorder_recovery_enabled",True)
        if type(recovery) is not bool:raise ValueError("recovery flag must be boolean")
        replay=raw.get("core_replay_enabled",False)
        if type(replay) is not bool:raise ValueError("Core replay flag must be boolean")
        settlement=raw.get("core_settlement_enabled",False)
        if type(settlement) is not bool:raise ValueError("Core settlement flag must be boolean")
        legacy_battery_mode=raw.get("recorder_legacy_battery_mode","unknown")
        if legacy_battery_mode not in ("unknown","charge_positive","discharge_positive"):raise ValueError("invalid legacy Recorder battery mode")
        thermal=raw.get("thermal_calibration_enabled",False)
        if type(thermal) is not bool:raise ValueError("thermal calibration flag must be boolean")
        if settlement and not replay:raise ValueError("Settlement requires Core trace archive")
        entities=validate_entities(raw["entities"])
        garage=GarageSettings.load(raw)
        multizone=ZoneSettings.load(raw)
        if multizone.enabled:
            if not garage.enabled:raise ValueError("multizone requires garage sensor")
            multizone.ids(entities["room"],garage.temperature_entity)
        if garage.enabled and set(garage.entities.values()) & set(entities.values()):raise ValueError("garage sensors must be independent")
        return cls(DBConfig(raw["db_host"],bounded_int("db_port",1,65535),
                     raw["db_name"],raw["db_user"],raw["db_password"],cal),
                   ZoneInfo(raw["timezone"]),bounded_int("history_days",14,90),
                   bounded_int("learning_interval_hours",6,168),bounded_int("forecast_interval_hours",1,24),
                   entities,recovery,bounded_int("recorder_recovery_hours",12,168),WeatherSettings.load(raw),replay,settlement,temperature_activation(raw.get("shared_temperature_from_utc")),thermal,FireplaceSettings.load(raw),garage,multizone,legacy_battery_mode)

class Status:
    def __init__(self,spool=None):
        self.spool=spool
        self.lock=threading.Lock()
        self.data={"version":__version__,"mode":"LEARNING","equipment":EQUIPMENT,"actuation":False,
                   "database":"WAITING_SCHEMA","collector":"WAITING","learning":"WAITING","forecast":"WAITING",
                   "last_poll_utc":None,"last_success_utc":None,"last_error_code":None,"catchup":None,
                   "ha_read_detail":None,"ha_read_retries":0,"last_ha_read_fault":None,
                   "channel_read_retries":0,"last_channel_read_incident":None,
                   "finalized_minute_utc":None,"last_written_utc":None,"last_written_minute_utc":None,"missed_minutes":0,
                   "research":"WAITING","research_error_code":None,
                   "writer":"WAITING","writer_error_code":None,
                   "writer_fault_kind":None,"writer_fault_status":None,"writer_failure_since_utc":None,
                   "writer_failure_seconds":0,
                   "recovery":"WAITING","recovery_lookback_hours":None,"recovery_checked_utc":None,"recovery_error_code":None,
                   "recovery_imported":{"quarters":0,"hours":0},"recovery_windows_pending":None,"recovery_unrecoverable":None,
                   "recent_recovery":"WAITING","recent_recovery_checked_utc":None,"recent_recovery_error_code":None,
                   "recent_recovery_pending":None,"gap_coverage":None,
                   "room_recovery":"WAITING","room_recovery_checked_utc":None,"room_recovery_error_code":None,
                   "room_recovery_imported":{"quarters":0,"hours":0},"room_recovery_pending":None,"room_recovery_unrecoverable":None,
                   "continuity_status":"WAITING","continuity":None,"continuity_checked_utc":None,"monitor_started_utc":None}
    def update(self,**kwargs):
        with self.lock:self.data.update(kwargs)
    def get(self):
        with self.lock:return dict(self.data)
    def view(self,at):
        s=self.get()
        s["outbox"]=self.spool.view() if self.spool is not None else None
        checked=s["continuity_checked_utc"] or s["monitor_started_utc"]
        if checked is not None and (aware(at)-aware(checked)).total_seconds()>180:
            s.update(continuity_status="MONITOR_STALE",continuity=None,gap_coverage=None)
        weather=s.get("weather_shadow")
        if weather and weather.get("state")=="IDLE" and weather.get("latest"):
            age=aware(at)-read_utc(weather["latest"]["received_at_utc"])
            if age>timedelta(hours=weather["interval_hours"]+1):
                s["weather_shadow"]=dict(weather,state="STALE")
        for key in ("radiation_archive","garage_climate"):
            collector=s.get(key)
            if collector and collector.get("checked_at_utc") is not None and (aware(at)-aware(collector["checked_at_utc"])).total_seconds()>1800:
                s[key]={"state":"STALE","research_only":True,"actuation":False,"checked_at_utc":collector["checked_at_utc"]}
        thermal=s.get("thermal_calibration")
        if thermal and thermal.get("checked_at_utc") is not None and (aware(at)-aware(thermal["checked_at_utc"])).total_seconds()>1800:
            s["thermal_calibration"]={"state":"STALE","research_only":True,"actuation":False,
                "checked_at_utc":thermal["checked_at_utc"],"source":thermal.get("source")}
        garage=s.get("garage_thermal")
        if garage and garage.get("checked_at_utc") is not None and (aware(at)-aware(garage["checked_at_utc"])).total_seconds()>1800:
            s["garage_thermal"]={"state":"STALE","research_only":True,"actuation":False,"checked_at_utc":garage["checked_at_utc"]}
        reference=s.get("thermal_reference_v2")
        if reference and reference.get("checked_at_utc") is not None and (aware(at)-aware(reference["checked_at_utc"])).total_seconds()>1800:
            s["thermal_reference_v2"]={k:v for k,v in reference.items() if k not in ("latest","preview")}
            s["thermal_reference_v2"]["state"]="STALE"
        multizone=s.get("multizone")
        if multizone and multizone.get("checked_at_utc") is not None and aware(at)-aware(multizone["checked_at_utc"])>timedelta(minutes=30):
            s["multizone"]={k:v for k,v in multizone.items() if k not in ("latest","fireplace_detection")}
            s["multizone"]["state"]="STALE"
        analysis=s.get("core_settlement_analysis")
        if analysis and analysis.get("checked_at_utc") is not None:
            checked=aware(analysis["checked_at_utc"])
            if (aware(at)-checked).total_seconds()>2*SETTLEMENT_ANALYSIS_INTERVAL:
                s["core_settlement_analysis"]={k:analysis[k] for k in
                    ("contract","research_only","actuation","checked_at_utc","invoice","savings","comparison","state")
                    if k in analysis}
                s["core_settlement_analysis"]["state"]="STALE"
        return s

def due(last,key,at,hours):
    return not last or aware(last[key])+timedelta(hours=hours)<=aware(at)

RECOVERY_FORECAST_QUARTERS=4

def recovery_forecast_due(recovered_total,last_forecast_recovered,threshold=RECOVERY_FORECAST_QUARTERS):
    if type(recovered_total) is not int or type(last_forecast_recovered) is not int or type(threshold) is not int or threshold<1:
        raise ValueError("recovery forecast threshold")
    return recovered_total-last_forecast_recovered>=threshold

class MinuteLoop:
    """Independent loops; no replay of elapsed minutes."""
    def loop(self):
        while not self.stop.is_set():
            self.tick()
            t=self.clock()
            self.stop.wait(max(.2,(minute_at(t)+MINUTE-t).total_seconds()+.15))

HA_RETRY_DELAYS=(2,5,10)
HA_LAST_POLL_SECONDS=35
HA_RETRY_TARGET_SECONDS=34  # one second of scheduling slack
HA_CAPTURE_DEADLINE_SECONDS=50

def ha_read_fault(exc):
    """Fixed diagnostic codes; never log exception text, URLs or credentials."""
    if isinstance(exc,HTTPError):
        return ("HA_HTTP_"+str(exc.code) if 100<=exc.code<=599 else "HA_HTTP_ERROR",
                exc.code in (408,429,500,502,503,504))
    cause=exc.reason if isinstance(exc,URLError) else exc
    if isinstance(cause,TimeoutError):return "HA_TIMEOUT",True
    if isinstance(exc,(URLError,ConnectionError)):return "HA_CONNECTION",True
    if isinstance(exc,(ValueError,TypeError)):return "HA_INVALID_RESPONSE",False
    return "HA_READ_ERROR",False


class Collector(MinuteLoop):
    """Read HA on time; persist locally even if MariaDB is locked or offline."""
    def __init__(self,opts,spool,status,stop,*,token,state_reader=get_states,clock=now,wait=None):
        self.options=opts;self.spool=spool;self.status=status;self.stop=stop
        self.token=token;self.state_reader=state_reader;self.clock=clock;self.wait=wait or stop.wait
        self.last_minute=spool.last_attempted();self.missed=0

    def _miss(self,minute,code,state,*,count=1):
        self.missed+=count
        self.status.update(collector=state,last_error_code=code,missed_minutes=self.missed)
        LOG.warning("HP collector gap reason=%s minute_utc=%s missing_attempts=%d",code,minute.isoformat(),count)

    def _retry_channels(self,states,sample,minute):
        """Bounded, scoped reads; preserve original values and the original minute.

        Only missing/unknown/unavailable numeric states get a retry. Each
        recovered value passes the same decoder at its actual capture time.
        HP operating flags are re-read as guards, never replaced; evidence
        of a mode change leaves the field for Recorder recovery.
        """
        mapping=self.options.entities
        quality=json.loads(sample["quality_json"])
        raw={s["entity_id"]:s for s in states if isinstance(s,dict) and s.get("entity_id") in mapping.values()}
        incidents={}
        pending=set()
        for key,reason in quality["issues"].items():
            entity=mapping[key]
            item=raw.get(entity)
            state=str(item.get("state","")).lower() if item is not None else ""
            if item is None:reason="MISSING"
            elif state in ("unknown","unavailable"):reason=state.upper()
            incidents[key]={"entity_id":entity,"reason":reason,"result":"UNRESOLVED"}
            if key in NUMERIC and reason in ("MISSING","UNKNOWN","UNAVAILABLE"):
                pending.add(key)
        if not incidents:return sample
        attempts=0
        for delay in HA_RETRY_DELAYS:
            if not pending or self.stop.is_set():break
            before=self.clock()
            if (before-minute).total_seconds()+delay>HA_RETRY_TARGET_SECONDS:break
            if (self.wait(delay) or self.stop.is_set() or self.clock()<=before
                    or (self.clock()-minute).total_seconds()>HA_LAST_POLL_SECONDS):break
            targets=set(pending)
            guard=set(FLAGS) if targets & HP_CHANNELS else set()
            attempts+=1
            self.status.update(channel_read_retries=attempts)
            try:
                retry_states=self.state_reader(self.token,mapping,
                    skip=frozenset((set(NUMERIC)|set(FLAGS))-(targets|guard)))
                retry_at=self.clock()
                if minute_at(retry_at)!=minute or (retry_at-minute).total_seconds()>HA_CAPTURE_DEADLINE_SECONDS:
                    break
                retry=decode_snapshot(retry_states,mapping,retry_at,skip=frozenset(set(NUMERIC)-targets))
                retry_quality=json.loads(retry["quality_json"])
            except Exception:
                # The successful initial snapshot is never discarded for a
                # failed optional read. HTTP retry diagnostics remain separate.
                continue
            flags_match=all(sample[k]!="UNKNOWN" and sample[k]==retry[k] for k in guard)
            for key in sorted(targets):
                if retry[key] is None:continue
                if key in HP_CHANNELS and not flags_match:
                    incidents[key]["result"]="MODE_UNCERTAIN"
                    pending.discard(key)
                    continue
                sample[key]=retry[key]
                quality["issues"].pop(key,None)
                if key=="room":quality["room_report"]=retry_quality["room_report"]
                incidents[key].update(result="RECOVERED",captured_at_utc=retry_at.isoformat())
                pending.discard(key)
        sample["numeric_present"]=sum(sample[k] is not None for k in NUMERIC)
        quality["channel_read"]={"attempts":attempts,"channels":incidents}
        sample["quality_json"]=json.dumps(quality,allow_nan=False)
        self.status.update(last_channel_read_incident={"minute_utc":minute.isoformat(),
                            "attempts":attempts,"channels":incidents})
        for key,incident in incidents.items():
            LOG.log(logging.INFO if incident["result"]=="RECOVERED" else logging.WARNING,
                    "HP channel read entity=%s reason=%s result=%s minute_utc=%s attempts=%d",
                    incident["entity_id"],incident["reason"],incident["result"],minute.isoformat(),attempts)
        return sample

    def tick(self):
        at=self.clock();minute=minute_at(at)
        if self.last_minute is not None:
            if minute<=self.last_minute:return
            skipped=int((minute-self.last_minute)/MINUTE)-1
            if skipped:self._miss(self.last_minute+MINUTE,"COLLECTOR_OVERRUN","MISSED_DEADLINE",count=skipped)
        self.last_minute=minute
        sample=None;captured=None
        try:
            if (at-minute).total_seconds()>HA_LAST_POLL_SECONDS:
                self._miss(minute,"LATE_POLL","MISSED_DEADLINE");return
            self.status.update(last_poll_utc=at.isoformat(),ha_read_retries=0,ha_read_detail=None,channel_read_retries=0)
            shared=temperature_active(minute,getattr(self.options,"shared_temperature_from",None))
            skip=TEMPERATURE_CHANNELS if shared else frozenset()
            # Retry only transient faults, within this sample's original minute.
            # Continue capped backoff through the available polling budget; reserve
            # 15 seconds after the last possible start for the HTTP/capture guard.
            # The target is one second before the hard last-start boundary.
            attempt=0
            while True:
                attempt+=1
                try:
                    states=self.state_reader(self.token,self.options.entities,skip=skip) if shared else self.state_reader(self.token,self.options.entities)
                    break
                except Exception as exc:
                    code,transient=ha_read_fault(exc)
                    fault={"code":code,"minute_utc":minute.isoformat(),"attempt":attempt}
                    self.status.update(ha_read_detail=code,last_ha_read_fault=fault)
                    remaining=HA_RETRY_TARGET_SECONDS-(self.clock()-minute).total_seconds()
                    # Do not spin on a sub-second remainder or exceed the deadline.
                    if not transient or remaining<1 or self.stop.is_set():
                        self._miss(minute,"HA_READ_FAILED","READ_ERROR")
                        LOG.info("HP HA read diagnostic=%s attempts=%d",code,attempt)
                        return
                    delay=min(HA_RETRY_DELAYS[min(attempt-1,len(HA_RETRY_DELAYS)-1)],remaining)
                    self.status.update(collector="HA_RETRYING",ha_read_retries=attempt)
                    before_wait=self.clock()
                    if (self.wait(delay) or self.stop.is_set() or self.clock()<=before_wait
                            or (self.clock()-minute).total_seconds()>HA_LAST_POLL_SECONDS):
                        self._miss(minute,"HA_READ_FAILED","READ_ERROR")
                        LOG.info("HP HA read diagnostic=%s attempts=%d",code,attempt)
                        return
            captured=self.clock()
            if minute_at(captured)!=minute or (captured-minute).total_seconds()>HA_CAPTURE_DEADLINE_SECONDS:
                self._miss(minute,"LATE_POLL","MISSED_DEADLINE");return
            try:sample=decode_snapshot(states,self.options.entities,captured,skip=skip)
            except Exception:
                self._miss(minute,"SNAPSHOT_INVALID","READ_ERROR");return
            sample=self._retry_channels(states,sample,minute)
        except Exception:
            self._miss(minute,"COLLECTOR_ERROR","ERROR")
        finally:
            # A missing-attempt marker carries no fabricated measurements. The
            # writer can advance its watermark only after processing this entry.
            try:self.spool.append(minute,sample)
            except Exception as exc:
                code="SPOOL_FULL" if isinstance(exc,SpoolFull) else "SPOOL_WRITE_FAILED"
                if sample is not None:self._miss(minute,code,"SPOOL_ERROR")
                else:
                    self.status.update(collector="SPOOL_ERROR",last_error_code=code)
                    LOG.warning("HP outbox capture error reason=%s minute_utc=%s",code,minute.isoformat())
            else:
                if sample is not None:
                    state="COLLECTING" if sample["numeric_present"] else "NO_VALID_NUMERIC"
                    self.status.update(collector=state,last_success_utc=captured.isoformat(),last_error_code=None,ha_read_detail=None)
                    if self.status.get()["ha_read_retries"]:
                        LOG.info("HP HA read recovered within minute retries=%d",self.status.get()["ha_read_retries"])
                    if not sample["numeric_present"]:
                        LOG.warning("HP collector quality=NO_VALID_NUMERIC minute_utc=%s",minute.isoformat())


SQL_WRITER_PERSISTENT_SECONDS=180

def sql_writer_fault(code,exc=None):
    """Fixed diagnostic classes; never infer a backup solely from a timeout."""
    if code=="DB_PASSWORD":return "SQL_CONFIGURATION",False,True
    if code.startswith("SPOOL_"):return "LOCAL_SPOOL",False,False
    errno=exc.args[0] if exc is not None and exc.args and type(exc.args[0]) is int else None
    if errno in (1205,1213,3572):return "SQL_LOCK_WAIT",True,False
    if isinstance(exc,TimeoutError) or errno in (1159,1161,1969,3024):return "SQL_TIMEOUT",True,False
    if isinstance(exc,ConnectionError) or errno in (1040,1053,2002,2003,2006,2013,2055):
        return "SQL_CONNECTION_INTERRUPTED",True,False
    if errno in (1044,1045,1049,1054,1142,1143,1146,1227) or (
            code=="SCHEMA_OR_CONNECTION_ERROR" and isinstance(exc,ValueError)):
        return "SQL_SCHEMA_OR_PERMISSION",False,True
    return "SQL_UNCLASSIFIED",False,False


class SQLWriter:
    """Single FIFO writer; a slow SQL operation never holds the outbox lock."""
    def __init__(self,opts,store,spool,status,stop,*,clock=now):
        self.options=opts;self.store=store;self.spool=spool;self.status=status;self.stop=stop
        self.clock=clock;self.schema_ready=False;self.failure_since=None

    def _error(self,code,db=None,exc=None):
        old=self.status.get();at=self.clock()
        if self.failure_since is None:self.failure_since=at
        seconds=max(0,int((at-self.failure_since).total_seconds()))
        kind,transient,hard=sql_writer_fault(code,exc)
        fault_status=("PERSISTENT" if hard or seconds>=SQL_WRITER_PERSISTENT_SECONDS else
                      "TRANSIENT" if transient else "UNCONFIRMED")
        fields={"writer":"RETRYING","writer_error_code":code,"writer_fault_kind":kind,
                "writer_fault_status":fault_status,"writer_failure_since_utc":self.failure_since.isoformat(),
                "writer_failure_seconds":seconds}
        if db is not None:fields["database"]=db
        self.status.update(**fields)
        if (old.get("writer_error_code"),old.get("writer_fault_kind"),old.get("writer_fault_status"))!=(code,kind,fault_status):
            LOG.warning("HP SQL writer retry reason=%s kind=%s status=%s elapsed_seconds=%d; pending retained",
                        code,kind,fault_status,seconds)

    def _clear_error(self,message):
        if self.failure_since is not None:
            LOG.info("HP SQL writer recovered; %s elapsed_seconds=%d",message,
                     max(0,int((self.clock()-self.failure_since).total_seconds())))
        self.failure_since=None
        return dict(writer_error_code=None,writer_fault_kind=None,writer_fault_status=None,
                    writer_failure_since_utc=None,writer_failure_seconds=0)

    def tick(self,limit=120):
        self.status.update(writer_checked_utc=self.clock().isoformat())
        if not self.options.database.password:
            self._error("DB_PASSWORD","WAITING_DB_PASSWORD");return
        if not self.schema_ready:
            try:
                self.store.check_schema()
                restored=self.store.reconcile_archived_samples(self.spool.acknowledged_samples())
            except Exception as exc:
                self._error("SCHEMA_OR_CONNECTION_ERROR","SCHEMA_OR_CONNECTION_ERROR",exc);return
            if isinstance(restored,int) and restored:
                LOG.warning("HP SQL restore reconciliation inserted missing archived samples count=%d",restored)
            self.schema_ready=True
            settled=self.spool.view()["settled_minute_utc"]
            self.status.update(database="CONNECTED",finalized_minute_utc=settled.isoformat() if settled else None)
        for _ in range(limit):
            if self.stop.is_set():return
            try:entry=self.spool.peek()
            except Exception as exc:
                self._error("SPOOL_READ_FAILED",exc=exc);return
            if entry is None:
                self.status.update(database="CONNECTED",writer="IDLE",**self._clear_error("outbox empty"));return
            minute,sample=entry
            self.status.update(writer="FLUSHING")
            if sample is not None:
                try:self.store.add_sample(sample)
                except Exception as exc:
                    self.schema_ready=False
                    self._error("SQL_WRITE_FAILED","WRITE_ERROR",exc);return
            try:self.spool.acknowledge(minute)
            except Exception as exc:
                self._error("SPOOL_ACK_FAILED",exc=exc);return
            # The checkpoint is durable and SQL committed (or no sample existed).
            # A gap marker is not proof of recovered SQL writes; only a committed
            # real sample (or an empty queue after schema validation) clears the incident.
            changes={"database":"CONNECTED","finalized_minute_utc":minute.isoformat()}
            if sample is not None:changes.update(self._clear_error("resuming FIFO replay"))
            if sample is not None:changes.update(last_written_utc=self.clock().isoformat(),last_written_minute_utc=minute.isoformat())
            self.status.update(**changes)

    def loop(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(15 if self.status.get()["writer_error_code"] else 2)

class ResearchWorker(MinuteLoop):
    """Single writer of rollups, learning runs and forecasts. Independent of polling."""
    def __init__(self,opts,store,status,stop,*,clock=now,performance=None,forecast_checkpoint=None):
        self.options=opts;self.store=store;self.status=status;self.stop=stop
        self.performance=performance
        self.forecast_checkpoint=forecast_checkpoint
        self.clock=clock;self.seed_learning_checked=False;self.seed_forecast_checked=False;self.recovery_quarters=0;self.room_recovery_quarters=0;self.forecast_recovery_quarters=0
        self.shared_counts={"room":0,"outdoor":0};self.shared_learning_count=0;self.shared_forecast_count=None;self.shared_checked=None
        self.context_blocked=None;self.context_probe=None
        self.context_values=None;self.context_origin=None;self.shared_waited_origin=None

    def calculate(self,kind,fn):
        return self.performance.calculate(kind,fn) if self.performance is not None else fn()

    def read_context(self,origin,at):
        # Share the bounded probe between recovery and the scheduled Core gate.
        # A new minute (or origin) re-reads committed rows, not a stale snapshot.
        if self.context_probe!=minute_at(at) or self.context_origin!=origin:
            rows=self.store.forecast_quarters(origin,1)
            self.context_values=inputs(rows,origin)
            self.context_probe=minute_at(at);self.context_origin=origin
        return self.context_values

    def shared_context_ready(self,origin,at):
        # Core publishes temperature independently after HP rolls up CO. Do not
        # run the 40-day fit or append a rejected issue solely due to that lag.
        # A requires 96 physical pairs; the newest pair must also be causally
        # available (including the existing one-minute commit safety margin).
        # Other historical availability is still B's independent qualification.
        values=self.read_context(origin,at)
        gaps=context_gaps(values,origin)
        physical_pairs=96-len(gaps)
        if not any(g["slot_start_utc"]==(origin-SLOT).isoformat() for g in gaps):
            gaps.extend(g for g in context_gaps(values,origin,at)
                        if g["slot_start_utc"]==(origin-SLOT).isoformat())
        if gaps:
            self.shared_waited_origin=origin
            self.status.update(forecast_context_retry={"state":"WAITING_SHARED_CONTEXT",
                "checked_at_utc":at.isoformat(),"origin_utc":origin.isoformat(),
                "paired_slots":96-len(gaps),"physical_paired_slots":physical_pairs,
                "gaps":gaps,"causal":True},
                research="WAITING_SHARED_CONTEXT")
        return not gaps

    def context_retry_due(self,batch,origin,at,status):
        # A rejected for missing recent context may retry before the 6h cadence.
        # On restart the persisted status permits one probe; after a full-context
        # rejection for another reason, wait for the ordinary cadence.
        if not batch or aware(batch["issued_at_utc"])>=origin:
            return False
        a_blocked=batch["status"]=="INSUFFICIENT_VALID_HISTORY" and self.context_blocked is not False
        shadow=status.get("model_shadow",{}).get("latest",{})
        b_blocked=(shadow.get("forecast_id")==batch.get("forecast_id") and
                   shadow.get("reason")=="MISSING_CAUSAL_24H_CONTEXT")
        if not (a_blocked or b_blocked):
            return False
        # At most one bounded 24h probe per minute; no 40-day fit until ready.
        if self.context_probe==minute_at(at):
            return False
        values=self.read_context(origin,at)
        gaps=context_gaps(values,origin,at if b_blocked else None)
        self.status.update(forecast_context_retry={"state":"WAITING_CONTEXT" if gaps else "READY",
             "checked_at_utc":at.isoformat(),"origin_utc":origin.isoformat(),
             "paired_slots":96-len(gaps),"gaps":gaps,"causal":b_blocked})
        return not gaps

    def restore_shared_forecast_baseline(self,batch,at):
        if batch is None:
            return 0
        if self.forecast_checkpoint is not None and batch.get("forecast_id"):
            try:count=self.forecast_checkpoint.load(batch["forecast_id"])
            except (OSError,ValueError,TypeError,KeyError):
                LOG.warning("HP forecast recovery checkpoint unreadable")
                count=None
            if count is not None and count<=self.shared_counts["outdoor"]:
                return count
        # Older batches predate the checkpoint. The writer confirms an issue
        # only within its origin quarter, so never count older arrivals again.
        close=aware(batch["issued_at_utc"])+SLOT
        counts=self.store.shared_recovery_counts(at,recorded_before=close)
        return None if counts is None else counts["outdoor"]

    def tick(self):
        s=self.status.get()
        if s["database"]!="CONNECTED" or s["finalized_minute_utc"] is None:return
        try:
            at=self.clock()
            cutoff=min(at,aware(s["finalized_minute_utc"])+MINUTE)
            self.status.update(research="ROLLUP")
            catch=self.store.materialize(at,self.options.timezone,finalized_through=cutoff)
            self.status.update(catchup=catch,research_checked_utc=self.clock().isoformat(),research_error_code=None)
            # Do not publish a forecast with a stale origin when the collector is
            # still committing the last minute of a quarter or rollups are behind.
            if not catch["caught_up"] or quarter_at(cutoff)<quarter_at(at):
                self.status.update(research="WAITING_ROLLUP");return
            end=quarter_at(at)
            received=s.get("recovery_imported",{}).get("quarters",0)
            if temperature_active(end,getattr(self.options,"shared_temperature_from",None)) and (
                    self.shared_checked is None or at-self.shared_checked>=timedelta(minutes=15)):
                counts=self.store.shared_recovery_counts(at)
                if counts is not None:
                    self.shared_counts=counts;self.shared_checked=at
            shared_learning=sum(self.shared_counts.values())
            shared_outdoor=self.shared_counts["outdoor"]
            recovered_new=received>self.recovery_quarters
            if recovered_new:
                self.seed_learning_checked=False;self.seed_forecast_checked=False
            last=self.store.latest_run()
            seed=self.store.seed_counts(at,self.options.history_days) if not (self.seed_learning_checked and self.seed_forecast_checked) else {}
            retry_learning=bool(not self.seed_learning_checked and seed.get("quarters") and last and last["status"].startswith("INSUFFICIENT"))
            room_received=s.get("room_recovery_imported",{}).get("quarters",0)
            if recovered_new or room_received>self.room_recovery_quarters or shared_learning>self.shared_learning_count or retry_learning or due(last,"finished_at_utc",at,self.options.learning_interval_hours):
                begun=self.clock()
                self.status.update(research="LEARNING")
                report,rows=self.calculate("LEARNING",lambda: evaluate_learning(self.store.quarters(end,self.options.history_days),end,self.options.history_days))
                if self.stop.is_set():return
                self.store.record_learning(report,begun,self.clock(),
                     rows[0].start if rows else None,end if rows else None)
                self.status.update(learning=report["status"])
                self.room_recovery_quarters=room_received
                self.recovery_quarters=received
                self.shared_learning_count=shared_learning
            elif last:
                self.status.update(learning=last["status"])
            self.seed_learning_checked=True
            if self.stop.is_set():return
            # If learning crossed a quarter boundary, materialize that new quarter
            # on the next tick before evaluating a forecast for the new origin.
            origin=quarter_at(self.clock())
            if origin!=end:
                self.status.update(research="WAITING_ROLLUP");return
            batch=self.store.latest_forecast_batch()
            if self.shared_checked is not None and self.shared_forecast_count is None:
                self.shared_forecast_count=self.restore_shared_forecast_baseline(batch,at)
            retry_forecast=bool(batch and (
                batch.get("model_kind")!=A_MODEL_KIND and aware(batch["issued_at_utc"])<origin
                or not self.seed_forecast_checked and seed.get("quarters") and batch["status"]!="RESEARCH_COMPLETE"))
            retry_recovery_forecast=(recovery_forecast_due(received,self.forecast_recovery_quarters) or
                self.shared_forecast_count is not None and
                recovery_forecast_due(shared_outdoor,self.shared_forecast_count))
            ordinary_due=retry_forecast or retry_recovery_forecast or due(batch,"issued_at_utc",origin,self.options.forecast_interval_hours)
            retry_context=not ordinary_due and self.context_retry_due(batch,origin,self.clock(),s)
            if ordinary_due or retry_context:
                # The canonical Core temperatures apply to the last CLOSED
                # quarter, not simply the current origin at cutover.
                if temperature_active(origin-SLOT,getattr(self.options,"shared_temperature_from",None)):
                    if not self.shared_context_ready(origin,self.clock()):
                        if batch:self.status.update(forecast=batch["status"])
                        return
                # A probe may itself have crossed a quarter boundary. Re-evaluate
                # on the next tick; never issue or consume the recovery trigger.
                if quarter_at(self.clock())!=origin:
                    self.status.update(research="WAITING_ROLLUP");return
                self.status.update(research="FORECASTING")
                r=self.calculate("FORECAST_CO",lambda: evaluate_quarterly(self.store.forecast_quarters(origin,self.options.history_days),origin,self.options.history_days))
                # Origin is a UTC quarter; never issue a now-stale batch after
                # computations overran that quarter.
                if self.stop.is_set():return
                if quarter_at(self.clock())!=origin:
                    self.status.update(research="WAITING_ROLLUP");return
                forecast_id=self.store.record_forecast(r,origin)
                context=r.get("input_quality",{}).get("a",{}).get("context_paired_slots")
                self.context_blocked=context is not None and context<96
                self.status.update(forecast_context_retry={"state":"ISSUED","origin_utc":origin.isoformat(),
                    "trigger":("SHARED_CONTEXT_READY" if self.shared_waited_origin==origin else
                               "CONTEXT_READY" if retry_context else "SCHEDULE_OR_RECOVERY"),
                    "paired_slots":context})
                self.shared_waited_origin=None
                self.forecast_recovery_quarters=received
                if self.shared_checked is not None:
                    self.shared_forecast_count=shared_outdoor
                    if self.forecast_checkpoint is not None:
                        try:self.forecast_checkpoint.save(forecast_id,shared_outdoor)
                        except (OSError,ValueError,TypeError):
                            LOG.warning("HP forecast issued; recovery checkpoint unavailable")
                self.status.update(forecast=r["status"],forecast_write_utc=self.clock().isoformat(),forecast_write_origin_utc=origin.isoformat(),forecast_input_quality=r.get("input_quality"),forecast_input_quality_batch_id=forecast_id)
            elif batch:
                self.status.update(forecast=batch["status"])
            self.seed_forecast_checked=True
            self.status.update(research="IDLE",research_error_code=None)
        except Exception:
            self.status.update(research="ERROR",research_error_code="SQL_OR_LEARNING")
            LOG.warning("HP research failed reason=SQL_OR_LEARNING; collector independent")

class ContinuityMonitor(MinuteLoop):
    """Independent read-only verification of committed samples, even without WebUI."""
    def __init__(self,opts,store,status,stop,*,clock=now):
        self.options=opts;self.store=store;self.status=status;self.stop=stop
        self.clock=clock;self.started=clock();self.previous=None
        self.status.update(monitor_started_utc=self.started.isoformat())

    def tick(self):
        at=self.clock()
        try:
            if not self.options.database.password:raise ValueError("configuration")
            data=self.store.continuity(at)
            latest=data["latest_minute_utc"]
            age=(at-aware(latest)).total_seconds() if latest is not None else None
            if latest is None and (at-self.started).total_seconds()<180:
                state="STARTING"
            elif age is None or age>=180:
                state="OUTAGE"
            elif data["missing_minutes"] or data["invalid_co_minutes"]:
                state="GAPS"
            else:
                state="OK"
            coverage=None
            if state=="GAPS":
                try:
                    coverage=self.store.gap_coverage(data,at,self.status.get()["finalized_minute_utc"])
                    if not isinstance(coverage,dict):coverage=None
                except Exception:
                    # An optional sidecar read cannot hide the raw continuity result.
                    coverage={"status":"READ_ERROR"}
            self.status.update(continuity_status=state,continuity=data,gap_coverage=coverage,continuity_checked_utc=self.clock().isoformat())
            if state!=self.previous:
                log=LOG.warning if state in {"GAPS","OUTAGE"} else LOG.info
                log("HP SQL continuity=%s missing_60m=%d invalid_co_60m=%d latest_utc=%s",
                    state,data["missing_minutes"],data["invalid_co_minutes"],
                    aware(latest).isoformat() if latest is not None else "NONE")
            self.previous=state
        except Exception:
            self.status.update(continuity_status="READ_ERROR",continuity=None,gap_coverage=None,continuity_checked_utc=self.clock().isoformat())
            if self.previous!="READ_ERROR":LOG.warning("HP SQL continuity=READ_ERROR")
            self.previous="READ_ERROR"

def json_default(obj):
    from datetime import date
    from decimal import Decimal
    if isinstance(obj,datetime):return aware(obj).isoformat()
    if isinstance(obj,date):return obj.isoformat()
    if isinstance(obj,Decimal):return float(obj)
    raise TypeError("not JSON serializable")

def make_handler(store,status,tz,*,allowed_ip=INGRESS_IP,clock=now,weather_store=None,shadow_store=None,weather_settings=None,operation_power=None,performance=None):
    class Handler(BaseHTTPRequestHandler):
        server_version="EMS-GPT-HP"
        sys_version=""
        def log_message(self,fmt,*args):
            # Avoid logging untrusted URL/query strings; no access token logs.
            pass
        def _send(self,body,content_type,code=200):
            self.send_response(code)
            self.send_header("Content-Type",content_type)
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'")
            self.end_headers();self.wfile.write(body)
        def _json(self,obj,code=200):
            self._send(json.dumps(obj,default=json_default,allow_nan=False,ensure_ascii=False).encode(),
                       "application/json; charset=utf-8",code)
        def _authorized(self):
            # Trust TCP peer only, never spoofable forwarded header.
            return self.client_address[0]==allowed_ip
        def _reject(self):
            self._json({"error":"METHOD_NOT_ALLOWED","actuation":False},405)
        do_POST=do_PUT=do_PATCH=do_DELETE=do_OPTIONS=_reject
        def do_GET(self):
            if not self._authorized():
                self._json({"error":"INGRESS_ONLY"},403);return
            url=urlsplit(self.path);path=url.path
            if path=="/live":
                self._json({"status":"LIVE","actuation":False});return
            if path=="/icon.png":
                self._send(Path(__file__).with_name("icon.png").read_bytes(),"image/png");return
            assets={"/":("index.html","text/html; charset=utf-8"),
                    "/index.html":("index.html","text/html; charset=utf-8"),
                    "/style.css":("style.css","text/css; charset=utf-8"),
                    "/app.js":("app.js","application/javascript; charset=utf-8")}
            if path in assets:
                f,kind=assets[path]
                self._send((WEB/f).read_bytes(),kind);return
            if path=="/api/dashboard":
                q=parse_qs(url.query,keep_blank_values=True)
                if set(q)-{"hours"} or "hours" in q and (len(q["hours"])!=1 or q["hours"][0] not in {"24","48","168","720"}):
                    self._json({"error":"INVALID_RANGE"},400);return
                from .dashboard import snapshot
                try:self._json(snapshot(store,status,tz,clock(),int(q.get("hours",["48"])[0]),operation_power,shadow_store,weather_settings))
                except Exception:self._json({"error":"DASHBOARD_UNAVAILABLE"},503)
                return
            if path=="/api/performance":
                q=parse_qs(url.query,keep_blank_values=True)
                if set(q)-{"hours"} or "hours" in q and (len(q["hours"])!=1 or q["hours"][0] not in {"1","6","24","48"}):
                    self._json({"error":"INVALID_RANGE"},400);return
                if performance is None:
                    self._json({"error":"PERFORMANCE_UNAVAILABLE"},503);return
                self._json(performance.snapshot(int(q.get("hours",["1"])[0])));return
            if path=="/api/temperatures":
                if url.query:
                    self._json({"error":"INVALID_QUERY"},400);return
                try:self._json(store.temperature_view(clock(),tz.key))
                except Exception:self._json({"error":"TEMPERATURE_VIEW_UNAVAILABLE"},503)
                return
            if path in {"/api/forecast-comparison","/api/daily-balance"}:
                if url.query:
                    self._json({"error":"INVALID_QUERY"},400);return
                from .monitor_comparison import comparison, daily_balance
                try:
                    self._json(comparison(store,clock(),tz) if path=="/api/forecast-comparison"
                               else daily_balance(store,operation_power,clock(),tz))
                except Exception:self._json({"error":"MONITOR_REPORT_UNAVAILABLE"},503)
                return
            if path=="/api/execution-report":
                if url.query:
                    self._json({"error":"INVALID_QUERY"},400);return
                from .research_reporting import execution_report
                try:self._json(execution_report(store,operation_power,clock(),tz,
                    shadow_store=shadow_store,shadow_site=getattr(weather_settings,"site_key",None)))
                except Exception:self._json({"error":"EXECUTION_REPORT_UNAVAILABLE"},503)
                return
            if path=="/api/instant-power" and operation_power is not None:
                if url.query:
                    self._json({"error":"INVALID_QUERY"},400);return
                try:self._json(operation_power.instant(clock()))
                except Exception:self._json({"error":"INSTANT_POWER_UNAVAILABLE"},503)
                return
            if path=="/api/operation-power" and operation_power is not None:
                q=parse_qs(url.query,keep_blank_values=True)
                if set(q)-{"hours"} or "hours" in q and (len(q["hours"])!=1 or q["hours"][0] not in {"24","48","168","720"}):
                    self._json({"error":"INVALID_RANGE"},400);return
                try:self._json(operation_power.report(clock(),int(q.get("hours",["168"])[0]),tz))
                except Exception:self._json({"error":"OPERATION_POWER_UNAVAILABLE"},503)
                return
            if path=="/api/status":
                s=status.view(clock())
                # Never busy-loop DB permission errors from the browser.
                s["data"]=None
                if s["database"]=="CONNECTED":
                    try:s["data"]=store.overview(tz,clock())
                    except Exception:s["database"]="READ_UNAVAILABLE"
                self._json(s);return
            if path=="/api/weather/snapshot" and weather_store is not None:
                q=parse_qs(url.query,keep_blank_values=True)
                import re
                if set(q)!={"id"} or len(q["id"])!=1 or not re.fullmatch(r"[a-f0-9]{64}",q["id"][0]):
                    self._json({"error":"INVALID_SNAPSHOT_ID"},400);return
                try:
                    data=weather_store.snapshot(q["id"][0])
                    self._json(data if data is not None else {"error":"NOT_FOUND"},200 if data is not None else 404)
                except Exception:self._json({"error":"WEATHER_READ_UNAVAILABLE"},503)
                return
            if path=="/api/shadow/forecast" and shadow_store is not None:
                if url.query:
                    self._json({"error":"INVALID_QUERY"},400);return
                try:self._json({"research_only":True,"actuation":False,"latest":shadow_store.latest(weather_settings.site_key)})
                except Exception:self._json({"error":"SHADOW_READ_UNAVAILABLE"},503)
                return
            if path not in {"/api/history","/api/forecast","/api/research-preview","/api/operations-report"}:
                self._json({"error":"NOT_FOUND"},404);return
            if status.get()["database"]!="CONNECTED":
                self._json({"status":"DATABASE_NOT_READY","steps":[],"rows":[]},503);return
            try:
                if path in {"/api/research-preview","/api/operations-report"}:
                    if url.query:
                        self._json({"error":"INVALID_QUERY"},400);return
                    from .research_reporting import preview, operations
                    end=quarter_at(clock())
                    if path=="/api/research-preview":
                        self._json(preview(store.forecast_quarters(end,7),end,tz))
                    else:
                        self._json(operations(*store.operation_rows(end),end,tz))
                elif path=="/api/history":
                    q=parse_qs(url.query,keep_blank_values=True)
                    if set(q)-{"hours"} or "hours" in q and (len(q["hours"])!=1 or q["hours"][0] not in {"24","48","168","720"}):
                        self._json({"error":"INVALID_RANGE"},400);return
                    hours=int(q.get("hours",["48"])[0])
                    end=hour_at(clock())+timedelta(hours=1)
                    self._json({"resolution":"hourly","rows":store.hourly(end,hours)})
                else:
                    if url.query:
                        self._json({"error":"INVALID_QUERY"},400);return
                    self._json(store.forecast_view())
            except Exception:
                self._json({"error":"READ_UNAVAILABLE"},503)
    return Handler

def main():
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    # Configuration errors must not expose option values (notably passwords).
    try:
        with open(OPTIONS_PATH,encoding="utf-8") as f:opts=Options.load(json.load(f))
    except Exception:
        LOG.error("Invalid or missing app options; check explicit entity mapping and SQL settings.")
        return 2
    try:spool=FileSpool()
    except Exception:
        LOG.error("HP outbox initialization failed; persisted data left untouched")
        return 2
    status=Status(spool);status.update(timezone=opts.timezone.key,recovery_lookback_hours=opts.recorder_recovery_hours);stop=threading.Event()
    store=Store(opts.database,opts.entities["room"],opts.shared_temperature_from,opts.entities["outdoor"])
    collector=Collector(opts,spool,status,stop,token=os.environ.get("SUPERVISOR_TOKEN",""))
    writer=SQLWriter(opts,Store(opts.database),spool,status,stop)
    performance=PerformanceMonitor()
    research=ResearchWorker(opts,store,status,stop,performance=performance,forecast_checkpoint=ForecastCheckpoint())
    monitor=ContinuityMonitor(opts,Store(opts.database,opts.entities["room"],opts.shared_temperature_from,opts.entities["outdoor"]),status,stop)
    recovery=RecoveryWorker(opts,Store(opts.database,opts.entities["room"],opts.shared_temperature_from,opts.entities["outdoor"]),status,stop,reader=RecorderReader(os.environ.get("SUPERVISOR_TOKEN",""),opts.entities),clock=now)
    room_recovery=RoomRecoveryWorker(opts,Store(opts.database,opts.entities["room"],opts.shared_temperature_from,opts.entities["outdoor"]),status,stop,
        reader=RecorderReader(os.environ.get("SUPERVISOR_TOKEN",""),opts.entities),clock=now)
    weather_store=WeatherStore(opts.database)
    weather=WeatherWorker(opts.weather,weather_store,status,stop)
    shadow_store=ShadowStore(opts.database,opts.entities["room"],opts.shared_temperature_from,opts.entities["outdoor"])
    operation_archive=OperationArchive(store.connection)
    operation_power=OperationPower(os.environ.get("SUPERVISOR_TOKEN",""),opts.entities,archive=operation_archive,
        garage_temperature_entity=opts.garage.temperature_entity if opts.garage.enabled else None,multizone=opts.multizone)
    shadow=ShadowWorker(opts,store,weather_store,shadow_store,status,stop,operation_power=operation_power)
    replay=ReplayWorker(opts.core_replay_enabled,ReplayArchive(opts.database),status,stop)
    audit=AuditWorker(opts.core_replay_enabled,ReplayArchive(opts.database),status,stop)
    economic_replay=EconomicReplayWorker(opts.core_replay_enabled,ReplayArchive(opts.database),status,stop)
    from .settlement_checkpoint import SettlementCheckpoint
    settlement=SettlementWorker(opts.core_settlement_enabled,SettlementStore(opts.database),status,stop,zone=opts.timezone,checkpoint=SettlementCheckpoint(),legacy_battery_mode=opts.recorder_legacy_battery_mode)
    settlement_analysis=SettlementAnalysisWorker(opts.core_settlement_enabled,SettlementAnalysisStore(opts.database),
        status,stop,opts.timezone,settlement_snapshot=lambda:settlement.analysis_snapshot)
    operation_recovery=OperationRecovery(operation_archive,request_json,os.environ.get("SUPERVISOR_TOKEN",""),opts.history_days,status,stop,now)
    thermal_history=Store(opts.database,opts.entities["room"],opts.shared_temperature_from,opts.entities["outdoor"])
    thermal=RadiationWorker(opts,thermal_history,ThermalStore(thermal_history.connection),status,stop)
    multizone=MultiZoneWorker(opts,thermal_history,ThermalStore(thermal_history.connection),status,stop)
    garage=GarageClimateWorker(opts,GarageStore(thermal_history.connection,opts.garage),
        GarageReader(os.environ.get("SUPERVISOR_TOKEN",""),opts.entities,opts.garage),thermal_history,ThermalStore(thermal_history.connection),status,stop)
    # Do not gate telemetry, SQL writer, recovery or rollups. Guard heavy research
    # ticks independently; ResearchWorker.calculate already gates just model work.
    for worker,kind in ((shadow,"WEATHER_SHADOW"),(replay,"TRACE_ARCHIVE"),(audit,"TRACE_AUDIT"),
            (economic_replay,"ECONOMIC_REPLAY"),(settlement,"SETTLEMENT"),(settlement_analysis,"SETTLEMENT_ANALYSIS"),
            (thermal,"RADIATION_ARCHIVE"),(garage,"GARAGE_CLIMATE"),(multizone,"MULTIZONE_THERMAL")):
        worker.tick=performance.serial_task(kind,worker.tick,stop)
    # Observation only: collector/recovery/writer ticks remain independent.
    for worker,kind in ((collector,"TELEMETRY"),(writer,"SQL_WRITER"),(research,"RESEARCH_WORKER"),
            (monitor,"CONTINUITY"),(recovery,"RECORDER_RECOVERY"),(room_recovery,"ROOM_RECOVERY"),
            (weather,"WEATHER_COLLECTOR"),(operation_recovery,"OPERATION_RECOVERY")):
        worker.tick=performance.observe_task(kind,worker.tick)
    threads=[threading.Thread(target=w.loop,daemon=True,name=name) for w,name in
             ((collector,"hp-collector"),(writer,"hp-sql-writer"),(research,"hp-research"),(monitor,"hp-continuity"),(recovery,"hp-recorder-recovery"),(room_recovery,"hp-room-recovery"),(weather,"hp-weather-shadow"),(shadow,"hp-model-shadow"),(replay,"hp-core-replay-archive"),(audit,"hp-core-trace-audit"),(economic_replay,"hp-core-economic-replay"),(settlement,"hp-core-settlement"),(settlement_analysis,"hp-settlement-analysis"),(operation_recovery,"hp-operation-recovery"),(thermal,"hp-radiation-archive"),(garage,"hp-garage-climate"),(multizone,"hp-multizone-thermal"))]
    server=ThreadingHTTPServer(("0.0.0.0",8099),make_handler(store,status,opts.timezone,weather_store=weather_store,shadow_store=shadow_store,weather_settings=opts.weather,operation_power=operation_power,performance=performance))
    def shutdown(*_):
        stop.set()
        threading.Thread(target=server.shutdown,daemon=True).start()
    signal.signal(signal.SIGTERM,shutdown);signal.signal(signal.SIGINT,shutdown)
    performance.start()
    for t in threads:t.start()
    LOG.info("EMS-GPT HP %s, LEARNING ONLY; no actuator",__version__)
    try:server.serve_forever(poll_interval=.5)
    finally:
        stop.set();performance.stop();server.server_close()
        deadline=time.monotonic()+20
        for t in threads:t.join(timeout=max(0,deadline-time.monotonic()))
    return 0

if __name__=="__main__":
    raise SystemExit(main())

