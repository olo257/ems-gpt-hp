"""INSERT-only thermal archive and satellite collector; offline legacy compatibility."""
from datetime import timedelta
from hashlib import sha256
import json
from .learning_data import aware, quarter_at, sqltime
from .thermal_radiation import Satellite, SOURCE, GRACE, site_key
from .thermal_calibration import evaluate, CONTRACT, CONTRACTS, FIREPLACE_CONTRACT, REFERENCE_V2_CONTRACT, HOUSE_ALGORITHM_REVISION, retry_probe_due, retry_data_ready, usable_input_stamps
from .weather_shadow import dump, now

RADIATION="ems_gpt_hp_thermal_radiation_15"
RUNS="ems_gpt_hp_thermal_runs"


class ThermalStore:
    def __init__(self,connection):self.connection=connection

    def radiation(self,site,start,end,*,recorded=None):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"SELECT slot_start_utc,irradiance_w_m2,native_seconds,raw_sha256,received_at_utc FROM {RADIATION} WHERE site_key=%s AND slot_start_utc>=%s AND slot_start_utc<%s ORDER BY slot_start_utc",(site,sqltime(start),sqltime(end)))
            rows=cur.fetchall()
            if recorded is not None:
                recorded.update({aware(r["slot_start_utc"]):aware(r["received_at_utc"]) for r in rows if r.get("received_at_utc") is not None})
            return {aware(r["slot_start_utc"]):(r["irradiance_w_m2"],r["native_seconds"],r["raw_sha256"]) for r in rows}

    def append_radiation(self,site,rows,received):
        import pymysql
        prepared=[]
        for t,(value,seconds,digest) in sorted(rows.items()):
            if quarter_at(t)!=t or t+timedelta(minutes=15)>received or not 0<=value<=1600 or seconds not in (600,900,1800,3600) or len(digest)!=64:
                raise ValueError("radiation row")
            prepared.append((site,sqltime(t),value,seconds,digest,sqltime(received),SOURCE))
        statement=(f"INSERT INTO {RADIATION} (site_key,slot_start_utc,irradiance_w_m2,native_seconds,raw_sha256,received_at_utc,source) "
                   "VALUES (%s,%s,%s,%s,%s,%s,%s)")
        count=0
        # Short bounded transactions, tolerant to duplicate-key races without
        # INSERT IGNORE (which could hide other data/permission failures).
        for i in range(0,len(prepared),384):
            page=prepared[i:i+384]
            with self.connection() as conn,conn.cursor() as cur:
                try:
                    cur.executemany(statement,page)
                except pymysql.err.IntegrityError as e:
                    if e.args[0]!=1062:raise
                    conn.rollback()
                    for row in page:
                        try:cur.execute(statement,row)
                        except pymysql.err.IntegrityError as exc:
                            if exc.args[0]!=1062:raise
                        else:count+=cur.rowcount
                else:count+=cur.rowcount
        return count

    def minute_circuit(self,start,end):
        """Strictly derive room-circuit power over complete 15-minute live windows.

        This recovers *mixed circuit attribution*, not missing minute samples.
        Tank minutes are known no-CO; ROOM requires valid heating path and signed
        water transfer. No mixed-mode guessing or use of partial quarters.
        """
        slot="TIMESTAMPADD(MINUTE,-MOD(MINUTE(minute_start_utc),15),minute_start_utc)"
        power=("CASE WHEN defrosting_state IN ('ON','OFF') AND internal_heater_state='OFF' "
               "AND external_heater_state='OFF' AND force_heater_state='OFF' "
               "AND twoway_valve_state='HEATING' THEN CASE "
               "WHEN threeway_valve_state='TANK' THEN 0 "
               "WHEN threeway_valve_state='ROOM' AND flow BETWEEN 0 AND 100 "
               "AND inlet BETWEEN 0 AND 85 AND outlet BETWEEN 0 AND 85 "
               "AND .06977*flow*(outlet-inlet) BETWEEN -30 AND 30 "
               "THEN .06977*flow*(outlet-inlet) END END")
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"SELECT {slot} AS slot_start_utc, AVG({power}) AS power_kw "
                        "FROM ems_gpt_hp_samples WHERE minute_start_utc>=%s AND minute_start_utc<%s "
                        f"GROUP BY {slot} HAVING COUNT(*)=15 AND COUNT({power})=15",(sqltime(start),sqltime(end)))
            return {aware(r["slot_start_utc"]):float(r["power_kw"]) for r in cur.fetchall()}

    def latest(self,site,accepted=False,*,contract=CONTRACT):
        if contract not in CONTRACTS:raise ValueError("thermal report contract")
        if contract==REFERENCE_V2_CONTRACT and accepted:return None
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"SELECT run_id,finished_at_utc,report_json,report_sha256 FROM {RUNS} WHERE site_key=%s AND contract=%s"+ (" AND accepted=1" if accepted else "")+" ORDER BY finished_at_utc DESC,run_id DESC LIMIT 1",(site,contract))
            row=cur.fetchone()
        if row is None:return None
        raw=row["report_json"]
        if sha256(raw.encode()).hexdigest()!=row["report_sha256"]:raise ValueError("thermal report integrity")
        report=json.loads(raw)
        if report.get("contract")!=contract or (accepted and report.get("accepted") is not True):raise ValueError("thermal report contract")
        if contract==REFERENCE_V2_CONTRACT and (report.get("accepted") is not False or report.get("parameters") is not None):
            raise ValueError("reference is never an accepted calibration")
        return {**report,"run_id":row["run_id"],"finished_at_utc":aware(row["finished_at_utc"]).isoformat()}

    def append_run(self,site,report,finished):
        # Same immutable input, site and algorithm produces same result.
        contract=report["contract"]
        if contract not in CONTRACTS:raise ValueError("thermal report contract")
        if contract==REFERENCE_V2_CONTRACT and (report.get("accepted") is not False or report.get("parameters") is not None):
            raise ValueError("reference is never an accepted calibration")
        import pymysql
        ident=sha256(dump([site,contract,report["input_sha256"],report["window_end_utc"]]).encode()).hexdigest()
        raw=dump(report);digest=sha256(raw.encode()).hexdigest()
        with self.connection() as conn,conn.cursor() as cur:
            try:
                cur.execute(f"INSERT INTO {RUNS} (run_id,site_key,contract,finished_at_utc,accepted,report_json,report_sha256) VALUES (%s,%s,%s,%s,%s,%s,%s)",(ident,site,contract,sqltime(finished),int(report["accepted"]),raw,digest))
            except pymysql.err.IntegrityError as e:
                if e.args[0]!=1062:raise
        return ident


class RadiationWorker:
    """Collect satellite irradiance; no model evaluation or calibration writes."""
    def __init__(self,opts,history,store,status,stop,*,provider=None,clock=now):
        self.opts=opts;self.history=history;self.store=store;self.status=status;self.stop=stop
        self.provider=provider or Satellite();self.clock=clock;self.last_fetch=None
        self.last_imported=0;self.archive_error=None
        self.radiation_retry_done=False;self.radiation_retry_result=None

    def tick(self):
        if not self.opts.thermal_calibration_enabled:
            self.publish({"state":"DISABLED","research_only":True,"actuation":False});return
        at=self.clock();state={"state":"WAITING","research_only":True,"actuation":False,"source":SOURCE}
        if not self.opts.weather.enabled:
            self.publish({**state,"state":"LOCATION_NOT_ENABLED"});return
        if self.status.get()["database"]!="CONNECTED":
            self.publish(state);return
        site=site_key(self.opts.weather)
        end=quarter_at(at-GRACE);start=quarter_at(at)-timedelta(days=self.opts.history_days)
        try:
            recorded={}
            radiation=self.store.radiation(site,start,end,recorded=recorded)
            # Extra retry once per six-hour cycle for older, bounded gaps only.
            # The same provider/native-overlap validator is used; no interpolation.
            def older_gaps():
                return {start+i*timedelta(minutes=15) for i in range(int((end-start)/timedelta(minutes=15)))
                        if start+i*timedelta(minutes=15)<end-timedelta(hours=6)
                        and start+i*timedelta(minutes=15) not in radiation}
            gaps=older_gaps()
            regular=self.last_fetch is None or at-self.last_fetch>=timedelta(hours=6)
            retry_gaps=not regular and not self.radiation_retry_done and 0<len(gaps)<=96 and at-self.last_fetch>=timedelta(hours=1)
            if regular or retry_gaps:
                if regular:
                    self.last_fetch=at;self.radiation_retry_done=False
                else:
                    self.radiation_retry_done=True
                self.archive_error=None
                try:
                    fetched=self.provider.fetch(self.opts.weather,start,end,self.opts.history_days)
                except Exception:
                    self.archive_error="RADIATION_PROVIDER_UNAVAILABLE"
                    if retry_gaps:self.radiation_retry_result="PROVIDER_UNAVAILABLE"
                else:
                    if self.stop.is_set():return
                    missing={t:v for t,v in fetched.items() if t not in radiation and start<=t<end and (regular or t in gaps)}
                    self.store.append_radiation(site,missing,self.clock())
                    # Read only durable, verified rows, never uncommitted fetched values.
                    recorded.clear()
                    radiation=self.store.radiation(site,start,end,recorded=recorded)
                    self.last_imported=len(missing)
                    if retry_gaps:self.radiation_retry_result="RECOVERED "+str(len(gaps)-len(gaps-radiation.keys()))+" / "+str(len(gaps))
            gaps=older_gaps()
            extra=self.after_collection(at,site,start,end,radiation,state)
            self.publish({**state,"state":"IDLE","archive_error":self.archive_error,
                "radiation_last_slot_utc":max(radiation,default=None),"radiation_last_write_utc":recorded.get(max(radiation,default=None)),"radiation_quarters":len(radiation),"expected_quarters":int((end-start)/timedelta(minutes=15)),
                "radiation_historical_missing":len(gaps),"radiation_retry_result":self.radiation_retry_result,
                "window_start_utc":start.isoformat(),"window_end_utc":end.isoformat(),**extra,
                "checked_at_utc":at.isoformat()})
        except Exception:
            # Optional schema/grants or inconsistent data never stop core learning.
            self.publish({**state,"state":"UNAVAILABLE","error_code":"RADIATION_SQL_OR_INPUT_ERROR","checked_at_utc":at.isoformat()})

    def loop(self):
        while not self.stop.is_set():
            self.tick();self.stop.wait(15*60)

    def publish(self,state):
        self.status.update(radiation_archive=state)

    def after_collection(self,at,site,start,end,radiation,state):
        return {}


class ThermalWorker(RadiationWorker):
    """Legacy offline compatibility only; never scheduled by the add-on."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.last_attempt=None;self.last_probe=None

    def publish(self,state):
        self.status.update(thermal_calibration=state)

    def after_collection(self,at,site,start,end,radiation,state):
        site=site_key(self.opts.weather)
        # Do not present an accepted model from another temperature mapping.
        scope_data=[site,HOUSE_ALGORITHM_REVISION,"HISTORICAL_TEMPERATURE_V1",sorted(self.opts.entities.items()),
            self.opts.shared_temperature_from.isoformat() if self.opts.shared_temperature_from is not None else None]
        fireplace=getattr(self.opts,"fireplace",None)
        enabled=fireplace is not None and fireplace.enabled
        contract=FIREPLACE_CONTRACT if enabled else CONTRACT
        if enabled:
            scope_data.extend([contract,fireplace.metadata()])
            state["fireplace"]=fireplace.metadata()
        scope=sha256(dump(scope_data).encode()).hexdigest()

        latest=self.store.latest(scope,contract=contract)
        accepted=self.store.latest(scope,accepted=True,contract=contract)
        # Run immediately on first enable, then at the configured learning cadence.
        # A new backfill allows a retry after 6h without replaying on each quarter.
        due=(latest is None or latest.get("algorithm_revision")!=HOUSE_ALGORITHM_REVISION or
             at-aware(latest["finished_at_utc"])>=timedelta(hours=self.opts.learning_interval_hours))
        retry=(self.last_imported>0 and (self.last_attempt is None or at-self.last_attempt>=timedelta(hours=6)))
        probe=retry_probe_due(latest,at,self.last_probe)
        if (due or retry or probe) and (self.last_attempt is None or at-self.last_attempt>=timedelta(minutes=15)):
            self.last_probe=at
            raw=self.history.quarters(end,self.opts.history_days,historical_temperature=True)
            # Cut to the explicit radiation window; a stale future row cannot be used.
            raw=[r for r in raw if start<=aware(r["slot_start_utc"])<end]
            inputs={t:(v,sha256(dump([seconds,digest]).encode()).hexdigest()) for t,(v,seconds,digest) in radiation.items()}
            minute_heat=self.store.minute_circuit(start,end)
            if due or retry or retry_data_ready(latest,usable_input_stamps(raw,inputs,end,self.opts.history_days,minute_heat)):
                self.last_attempt=at
                report=evaluate(raw,inputs,end,self.opts.history_days,minute_heat,fireplace=fireplace)
                if self.stop.is_set():return
                self.store.append_run(scope,report,self.clock());self.last_imported=0
                latest=self.store.latest(scope,contract=contract);accepted=self.store.latest(scope,accepted=True,contract=contract)
        return {"latest":latest,"accepted":accepted}
