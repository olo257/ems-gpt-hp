"""Actual A/B/C comparison; separate worker, append-only MariaDB, no actuation.

A is copied from its existing batch, not reissued; availability of historical
measurements is conservative (never backdate recovered Recorder rows).
"""
from dataclasses import dataclass
from datetime import timedelta
from functools import lru_cache
from hashlib import sha256
import json
import logging
from time import perf_counter
from .hourly import SLOT, HORIZON_SLOTS
from .learning_data import aware, quarter_at
from .learning_store import Store
from .forecast_inputs import A_MODEL_KIND, INPUT_CONTRACT, normalize, inputs, quality, number
from .energy_forecast import CHANNELS as ENERGY_CHANNELS, CONTRACT as ENERGY_CONTRACT, LOOKBACK as ENERGY_LOOKBACK, profile
from .monitor_comparison import canonical_actuals
from .weather_research import Observation, Weather, issue
from .modulation_research import MODEL_KIND as C_PLUS_MODEL_KIND
from .weather_shadow import PROVIDER, sql, dump, now

TABLE="ems_gpt_hp_shadow_forecasts"
LOG=logging.getLogger("ems-gpt-hp")
DAYS=40


def observations(rows):
    """Native 5-min means are kW; live rollups additionally store kWh.
    No unmeasured zero, incomplete quarter, or fabricated defrost duration.
    """
    normalized=[normalize(r) for r in rows]
    return [Observation(n.quarter,n.available_at,n.humidity_pct,n.defrost_minutes,n.signed_water_proxy_kw,
                        n.compressor_hz,n.operating_mode)
            for n in normalized if n.quarter.electric_kw is not None and n.available_at is not None]


@dataclass(frozen=True)
class LiveVintage:
    digest: str # actual archived snapshot ID, not invented upstream issue
    received_at: object


class LiveArchive:
    def __init__(self,weather,settings,decisions,pinned=None):
        self.weather,self.settings,self.decisions=weather,settings,decisions
        self.pinned=pinned or {}
    def select(self,origin,provider,max_age_hours=12):
        if origin in self.pinned and self.pinned[origin] is None:return None
        return self._select(origin,provider,self.decisions.get(origin,origin),self.pinned.get(origin),max_age_hours)

    def select_recorded(self,origin,provider,cutoff,snapshot_id):
        # A recorded missing snapshot cannot be replaced with a later lookup.
        if snapshot_id is None:return None
        return self._select(origin,provider,cutoff,snapshot_id,12)

    def _select(self,origin,provider,cutoff,snapshot_id,max_age_hours):
        if provider!=PROVIDER:return None
        found=self.weather.select_as_of(self.settings,origin,max_age_hours,
                                         decision_at=cutoff,snapshot_id=snapshot_id)
        if found is None:return None
        meta,rows=found
        return LiveVintage(meta["snapshot_id"],aware(meta["received_at_utc"])),tuple(
            Weather(aware(r["slot_start_utc"]),r["temperature_c"],r["humidity_pct"],
                    r["irradiance_w_m2"],r["wind_m_s"]) for r in rows)


def checked_payload(row):
    raw=row["payload_json"]
    if sha256(raw.encode()).hexdigest()!=row["payload_sha256"]:raise ValueError("shadow integrity")
    return json.loads(raw)


class ShadowStore(Store):
    def exists(self,forecast_id):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"SELECT forecast_id FROM {TABLE} WHERE forecast_id=%s",(forecast_id,))
            return cur.fetchone() is not None

    def decision_candidates(self,site,end):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"""SELECT origin_utc,decision_at_utc,weather_snapshot_id,forecast_id FROM {TABLE}
                WHERE site_key=%s AND origin_utc>=%s AND origin_utc<%s ORDER BY origin_utc,decision_at_utc,forecast_id""",
                (site,sql(end-timedelta(days=DAYS)),sql(end)))
            return [(aware(r["origin_utc"]),aware(r["decision_at_utc"]),r["weather_snapshot_id"],r["forecast_id"])
                    for r in cur.fetchall()]

    def decisions(self,site,end):
        # Legacy diagnostic view; training uses every recorded candidate.
        result={}
        for origin,cutoff,snapshot,_ in self.decision_candidates(site,end):
            result.setdefault(origin,(cutoff,snapshot))
        return result

    def append(self,batch,decision,finished,site,report):
        import pymysql
        origin=aware(batch["issued_at_utc"])
        if not origin<=decision<=finished<origin+SLOT or len(report["steps"])!=HORIZON_SLOTS:
            raise ValueError("invalid shadow issuance")
        if any(aware(s["start_utc"])!=origin+i*SLOT for i,s in enumerate(report["steps"])):
            raise ValueError("invalid shadow horizon")
        report={**report,"decision_at_utc":decision.isoformat(),"finished_at_utc":finished.isoformat()}
        payload=dump(report)
        with self.connection() as conn,conn.cursor() as cur:
            try:
                cur.execute(f"""INSERT INTO {TABLE} (forecast_id,origin_utc,decision_at_utc,finished_at_utc,
                    site_key,weather_snapshot_id,status,reason,payload_sha256,payload_json)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (batch["forecast_id"],sql(origin),sql(decision),sql(finished),site,report.get("weather_digest"),
                     report["status"],report.get("reason"),sha256(payload.encode()).hexdigest(),payload))
            except pymysql.err.IntegrityError as exc:
                if not exc.args or exc.args[0]!=1062:raise
                return False
        return True

    def latest(self,site,*,include_payload=True):
        with self.connection() as conn,conn.cursor() as cur:
            columns="*" if include_payload else "forecast_id,origin_utc,decision_at_utc,finished_at_utc,site_key,weather_snapshot_id,status,reason,payload_sha256"
            cur.execute(f"SELECT {columns} FROM {TABLE} WHERE site_key=%s ORDER BY origin_utc DESC,finished_at_utc DESC LIMIT 1",(site,))
            row=cur.fetchone()
            if row:
                if not include_payload:return {"metadata":row}
                payload=checked_payload(row);del row["payload_json"]
                return {"metadata":row,"report":payload}
            return None

    @lru_cache(maxsize=2)
    def execution_energy_forecasts(self,site,start,end):
        """One strictly prior archived energy profile per quarter of the report."""
        if end-start!=timedelta(days=7):
            raise ValueError("execution energy window")
        result={}
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"""SELECT origin_utc,finished_at_utc,
                JSON_EXTRACT(payload_json,'$.energy_forecast') AS profile_json,
                JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.energy_forecast_sha256')) AS profile_sha
                FROM {TABLE} WHERE site_key=%s AND origin_utc>=%s AND origin_utc<%s
                AND JSON_CONTAINS_PATH(payload_json,'one','$.energy_forecast')=1
                ORDER BY origin_utc,finished_at_utc,forecast_id LIMIT 865""",
                (site,sql(start-HORIZON_SLOTS*SLOT),sql(end)))
            rows=cur.fetchall()
            if len(rows)>864:
                raise ValueError("execution energy profile limit")
            for row in rows:
                origin,finished=aware(row["origin_utc"]),aware(row["finished_at_utc"])
                data=json.loads(row["profile_json"])
                if data.get("contract")!=ENERGY_CONTRACT:
                    continue
                if (sha256(dump(data).encode()).hexdigest()!=row["profile_sha"]
                        or aware(data["origin_utc"])!=origin or not origin<=finished<origin+SLOT):
                    raise ValueError("energy profile integrity")
                channels=data["channels"]
                if set(channels)!=set(ENERGY_CHANNELS) or any(
                        not isinstance(values,list) or len(values)!=HORIZON_SLOTS for values in channels.values()):
                    raise ValueError("energy profile channels")
                for i in range(1,HORIZON_SLOTS):
                    stamp=origin+i*SLOT
                    if start<=stamp<end and finished<=stamp:
                        result[stamp]={channel:number(channels[channel][i],*limits)
                                       for channel,limits in ENERGY_CHANNELS.items()}
        return result

    def first_origin(self,site):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute(f"""SELECT s.origin_utc AS origin FROM {TABLE} s
                JOIN ems_gpt_hp_forecast_batches a ON a.forecast_id=s.forecast_id
                WHERE s.site_key=%s AND a.model_kind=%s
                AND JSON_UNQUOTE(JSON_EXTRACT(s.payload_json,'$.input_contract'))=%s
                ORDER BY s.origin_utc LIMIT 1""",
                (site,A_MODEL_KIND,INPUT_CONTRACT))
            row=cur.fetchone()
            return aware(row["origin"]) if row else None

    def eligible_origins(self,end,start):
        with self.connection() as conn,conn.cursor() as cur:
            cur.execute("""SELECT DISTINCT issued_at_utc FROM ems_gpt_hp_forecast_batches
                WHERE issued_at_utc>=%s AND issued_at_utc<=%s AND status='RESEARCH_COMPLETE' AND model_kind=%s""",
                (sql(start),sql(end-48*timedelta(hours=1)),A_MODEL_KIND))
            return {aware(r["issued_at_utc"]) for r in cur.fetchall()}

    def batches(self,site,end):
        """One ordered immutable report at a time; no buffered 40-day payload list."""
        from pymysql.cursors import SSDictCursor
        with self.connection() as conn,conn.cursor(SSDictCursor) as cur:
            cur.execute(f"""SELECT forecast_id,origin_utc,payload_json,payload_sha256 FROM {TABLE}
                WHERE site_key=%s AND origin_utc>=%s AND origin_utc<%s
                ORDER BY origin_utc,decision_at_utc,forecast_id LIMIT 3840""",
                (site,sql(end-timedelta(days=DAYS)),sql(end)))
            for row in cur:
                yield aware(row["origin_utc"]),checked_payload(row)


def attach_a(report,view):
    indexed={aware(s["slot_start_utc"]):s["candidate_kwh"] for s in view["steps"]}
    for step in report["steps"]:
        step["a_kwh"]=indexed.get(aware(step["start_utc"]))
    report["a_forecast_id"]=view["batch"]["forecast_id"]
    report["a_status"]=view["batch"]["status"]
    report["a_model_kind"]=view["batch"].get("model_kind","UNKNOWN")
    return report


def metrics(batches,obs,cutoff,eligible_origins=None,archive_started_at=None):
    """Evaluate matured actual matched slots only; issue overlap is explicit."""
    actual={r.quarter.start:r.quarter.electric_kw*.25 for r in obs
            if r.available_at<=cutoff}
    # Keep only origin IDs and fixed-size accumulators; never retain payloads.
    ranges=(("0_6h",0,24),("6_24h",24,96),("24_48h",96,192),("all",0,192))
    comparisons=(("A_B","a_kwh","weather_kwh"),
                 ("B_C_matched","weather_matched_kwh","weather_defrost_kwh"),
                 ("NO_RH_B_matched","weather_no_humidity_kwh","weather_kwh"),
                 ("B_ABSOLUTE_RH_matched","weather_kwh","weather_absolute_humidity_kwh"),
                 ("C_C_PLUS_matched","c_plus_c_matched_kwh","c_plus_kwh"))
    stats={name:{label:[0,0.,0.,0.,0.,0.] for label,_,_ in comparisons} for name,_,_ in ranges}
    seen=set();matured_dates=set();full=0;derived_eligible=0;mod_issues=c_available=cp_available=0
    for origin,report in batches:
        # First eligible cohort report per origin, regardless of prediction quality.
        if origin in seen:continue
        seen.add(origin)
        steps=report["steps"]
        finished=aware(report["finished_at_utc"]) if report.get("finished_at_utc") else None
        mod=report.get("c_plus_model_kind")==C_PLUS_MODEL_KIND
        humidity=report.get("humidity_study_kind")=="MATCHED_RH_ABSOLUTE_V1"
        for name,lo,hi in ranges:
            for label,base,challenger in comparisons:
                if label in ("NO_RH_B_matched","B_ABSOLUTE_RH_matched") and not humidity:continue
                if label=="C_C_PLUS_matched" and not mod:continue
                n,ea,eb,ba,bb,total=stats[name][label]
                for step in steps[lo:hi]:
                    t=aware(step["start_utc"])
                    if finished and t<finished:continue
                    y=actual.get(t);a=step.get(base);b=step.get(challenger)
                    if y is None or a is None or b is None:continue
                    n+=1;ea+=abs(a-y);eb+=abs(b-y);ba+=a-y;bb+=b-y;total+=y
                stats[name][label]=[n,ea,eb,ba,bb,total]
        if origin+HORIZON_SLOTS*SLOT<=cutoff:
            matured_dates.add(origin.date())
            eligible_here=(all(s.get("a_kwh") is not None for s in steps) if eligible_origins is None else origin in eligible_origins)
            derived_eligible+=int(eligible_here)
            full+=int(eligible_here and all(s.get("a_kwh") is not None and s.get("weather_kwh") is not None for s in steps))
            if mod:
                mod_issues+=1
                c_available+=sum(s.get("weather_defrost_kwh") is not None for s in steps)
                cp_available+=sum(s.get("c_plus_kwh") is not None for s in steps)
    bands={}
    for name,row in stats.items():
        bands[name]={}
        for label,(n,ea,eb,ba,bb,total) in row.items():
            bands[name][label]={"paired_slots":n,"base_mae_kwh":ea/n if n else None,
                            "challenger_mae_kwh":eb/n if n else None,
                            "base_bias_kwh":ba/n if n else None,"challenger_bias_kwh":bb/n if n else None,
                            "base_wape":ea/total if total else None,"challenger_wape":eb/total if total else None}
    eligible=derived_eligible if eligible_origins is None else len(eligible_origins)
    days=len(matured_dates)
    availability=full/eligible if eligible else None
    ab=bands["all"]["A_B"]
    improvement=(1-ab["challenger_mae_kwh"]/ab["base_mae_kwh"]
                 if ab["base_mae_kwh"] not in (0,None) else None)
    first=archive_started_at or (min(seen) if seen else None)
    observed_days=(cutoff-first).total_seconds()/86400 if first else 0
    # 40-day evaluation window has at most 38 fully matured issue days.
    screen=("COLLECTING" if observed_days<40 or days<38 or availability is None or improvement is None else
            "OFFLINE_REVIEW_REQUIRED" if availability>=.95 and improvement>=.05 else "CRITERIA_NOT_MET")
    # C+ is a separate validation cohort; existing A/B/C history is untouched.
    c_plus={"model_kind":C_PLUS_MODEL_KIND,"matured_issues":mod_issues,
            "candidate_available_slots":cp_available,"original_c_available_slots":c_available,
            "possible_slots":mod_issues*HORIZON_SLOTS,
            "coverage_of_original_c":cp_available/c_available if c_available else None,
            "promotion":"NOT_AUTHORIZED"}
    return {"actual_only":True,"overlapping_issue_windows":True,"issues":len(seen),
            "matured_issue_days":days,"observed_days":round(observed_days,2),"eligible_a_issues":eligible,"full_b_issues":full,
            "b_availability":availability,"mae_improvement":improvement,"accuracy_screen":screen,"horizons":bands,
            "promotion":"NOT_AUTHORIZED","economic_replay":"PENDING_ACTUAL_CORE_REPLAY","c_plus":c_plus}


def readiness(report):
    """Count qualifying training days, not simply elapsed calendar days."""
    from .weather_research import MIN_ARCHIVED_ISSUE_DAYS
    from .modulation_research import MIN_ISSUE_DAYS
    if not report:
        return {}
    vintages=report.get("training_vintages")
    # Earlier gates may have prevented counting historical issues at all.
    counted=(report.get("reason") in ("INSUFFICIENT_ARCHIVED_ISSUES","INSUFFICIENT_WEATHER_TRAINING")
             or report.get("status")=="RESEARCH_FORECAST")
    bc=len(vintages) if counted and isinstance(vintages,list) else None
    qualification=report.get("training_qualification")
    c_days=sum(d["c"]["examples"]>0 for d in qualification) if qualification is not None else None
    cp=report.get("c_plus_training_issue_days")
    return {"bc_issue_days":bc,"c_issue_days":c_days,"bc_required_issue_days":MIN_ARCHIVED_ISSUE_DAYS,
            "bc_missing_issue_days":max(0,MIN_ARCHIVED_ISSUE_DAYS-bc) if bc is not None else None,
            "c_plus_issue_days":cp,"c_plus_required_issue_days":MIN_ISSUE_DAYS,
            "c_plus_missing_issue_days":max(0,MIN_ISSUE_DAYS-cp) if type(cp) is int and counted else None}


class ShadowWorker:
    def __init__(self,opts,store,weather,archive,status,stop,*,clock=now,operation_power=None):
        self.opts,self.store,self.weather,self.archive=opts,store,weather,archive
        self.status,self.stop,self.clock=status,stop,clock
        self.operation_power=operation_power
        self.last_metrics=None;self.summary=None;self.last_id=None;self.quality_id=None;self.latest_quality=None;self.latest_modulation=None;self.latest_readiness={};self.latest_qualification=None;self.latest_mapping=None
    def tick(self):
        if not self.opts.weather.enabled:
            self.status.update(model_shadow={"state":"DISABLED","actuation":False});return
        if self.status.get()["database"]!="CONNECTED":return
        try:
            view=self.store.forecast_view();batch=view["batch"];at=self.clock()
            site=self.opts.weather.site_key
            # Check optional table before performing any historical workload.
            latest=self.archive.latest(site,include_payload=False)
            if batch and batch["forecast_id"]!=self.last_id:
                origin=aware(batch["issued_at_utc"])
                if origin==quarter_at(at) and not self.archive.exists(batch["forecast_id"]):
                    # Wait until final quarter has a conservatively available timestamp.
                    history=self.store.causal_forecast_history(origin,min(DAYS,self.opts.history_days))
                    decision=self.clock()
                    if quarter_at(decision)!=origin:return
                    if history.pending_latest(origin,decision):return
                    rows,source_meta=history.rows(decision,current=True)
                    obs=observations(rows)
                    def historical(cutoff):
                        selected,meta=history.rows(cutoff)
                        return ({r.quarter.start:r for r in observations(selected)} if selected is not None else None,meta)
                    prior=self.archive.decision_candidates(site,origin)
                    adapter=LiveArchive(self.weather,self.opts.weather,{origin:decision})
                    began=perf_counter()
                    report=issue(obs,adapter,origin,PROVIDER,decision_at=decision,
                                 historic_candidates=prior,include_modulation=True,historical_history=historical)
                    report["temperature_mapping"]=source_meta
                    report["historical_selection_contract"]="AS_OF_WHOLE_ROW_V1"
                    report["input_contract"]=INPUT_CONTRACT
                    report["input_quality"]=quality(inputs(rows,origin),origin,decision,days=min(DAYS,self.opts.history_days))
                    if self.operation_power is not None:
                        co,dhw,_=canonical_actuals(self.store,self.operation_power,origin-ENERGY_LOOKBACK,
                                                   origin,with_recorded=True)
                        energy=profile(co,dhw,origin,decision,self.opts.timezone)
                        report["energy_forecast"]=energy
                        report["energy_forecast_sha256"]=sha256(dump(energy).encode()).hexdigest()
                    report["forecast_runtime_ms"]=round((perf_counter()-began)*1000,3)
                    if self.stop.is_set():return
                    finished=self.clock()
                    if quarter_at(finished)!=origin:return
                    self.archive.append(batch,decision,finished,site,attach_a(report,view))
                    latest=self.archive.latest(site,include_payload=False)
                self.last_id=batch["forecast_id"]
            if self.last_metrics is None or at-self.last_metrics>=timedelta(hours=1):
                obs=observations(self.store.forecast_quarters(quarter_at(at),min(DAYS,self.opts.history_days)))
                first=self.archive.first_origin(site)
                start=max(first,quarter_at(at)-timedelta(days=DAYS)) if first else quarter_at(at)
                eligible=self.archive.eligible_origins(at,start)
                excluded=0
                def cohort(batches):
                    nonlocal excluded
                    for t,r in batches:
                        if r.get("input_contract")==INPUT_CONTRACT and r.get("a_model_kind")==A_MODEL_KIND:
                            yield t,r
                        else:excluded+=1
                batches=self.archive.batches(site,quarter_at(at))
                try:
                    self.summary=metrics(cohort(batches),obs,self.clock(),eligible,first)
                finally:
                    if hasattr(batches,"close"):batches.close()
                self.summary.update(input_contract=INPUT_CONTRACT,a_model_kind=A_MODEL_KIND,
                                    excluded_legacy_issues=excluded)
                self.last_metrics=at
            meta=latest["metadata"] if latest else {}
            if meta.get("forecast_id")!=self.quality_id:
                archived=self.archive.latest(site)
                self.latest_quality=archived["report"].get("input_quality") if archived else None
                self.latest_modulation=({k:v for k,v in archived["report"].items() if k.startswith("c_plus_")
                                         and k!="c_plus_training_vintages"} if archived else None)
                self.latest_readiness=readiness(archived["report"] if archived else None)
                self.latest_qualification=archived["report"].get("training_qualification") if archived else None
                self.latest_mapping=archived["report"].get("temperature_mapping") if archived else None
                self.quality_id=archived["metadata"]["forecast_id"] if archived else None
            self.status.update(model_shadow={"state":"IDLE","actuation":False,"checked_at_utc":self.clock(),"latest":meta,
                                              "metrics":self.summary,"input_quality":self.latest_quality,"c_plus":self.latest_modulation,"readiness":self.latest_readiness,"training_qualification":self.latest_qualification,"temperature_mapping":self.latest_mapping})
        except Exception:
            previous=self.status.get().get("model_shadow",{})
            self.status.update(model_shadow={"state":"UNAVAILABLE","actuation":False,
                                              "error_code":"SHADOW_READ_OR_WRITE_FAILED"})
            if previous.get("state")!="UNAVAILABLE":
                LOG.warning("HP model shadow unavailable; collector and forecast A independent")
    def loop(self):
        while not self.stop.is_set():
            self.tick();self.stop.wait(60)

