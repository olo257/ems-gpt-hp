"""Bounded read-only comparison of archived forecasts and cumulative energy."""
from datetime import timedelta, timezone
from math import fsum
from .learning_data import aware, day_bounds, quarter_at
from .forecast_inputs import normalize, number, A_MODEL_KIND
from .history_seed import LIVE_SOURCE
from .operation_power import CHANNELS

Q = timedelta(minutes=15)
HEAT_MODES = {"Heat+DHW", "Heat only", "Auto(Heat)+DHW", "Auto(Heat)"}


def core_local_utc(value, zone):
    """Core writes local DATETIME for plan publication. Refuse ambiguous folds."""
    if value.tzinfo is not None:
        return aware(value)
    candidates = {value.replace(tzinfo=zone, fold=f).astimezone(timezone.utc) for f in (0, 1)}
    valid = [t for t in candidates if t.astimezone(zone).replace(tzinfo=None) == value]
    return valid[0] if len(valid) == 1 else None


def published_core(store, at, zone):
    """Read one accepted production plan, not mutable current slot forecasts.

    No inferred zeros or forecasts from rejected/independent attempts. Core's
    stage forecast is conditioning energy (CO or cooling), excluding CWU.
    """
    local = aware(at).astimezone(zone).replace(tzinfo=None)
    with store.connection() as conn, conn.cursor() as cur:
        cur.execute("""SELECT run_id,published_at,expected_slots FROM ems_gpt_plan_runs
            WHERE status='PUBLISHED' AND validation_status='ACCEPTED'
              AND published_at >=%s AND published_at <=%s
            ORDER BY published_at DESC,run_id DESC LIMIT 1""",
            (local-timedelta(hours=72),local))
        batch = cur.fetchone()
        if not batch:
            return dict(status="NO_PLAN", steps=[])
        issued = core_local_utc(batch["published_at"], zone)
        if issued is None or issued > aware(at):
            return dict(status="AMBIGUOUS_PUBLICATION", steps=[])
        cur.execute("""SELECT slot_start_utc,forecast_heat_pump_load_kwh
            FROM ems_gpt_plan_stage_rows WHERE run_id=%s
            ORDER BY slot_start_utc LIMIT 193""", (batch["run_id"],))
        rows = list(cur.fetchall())
        # Metadata is optional; do not identify conditioning as CO if the
        # run's actual HP mode cannot be established.
        mode = model = None
        try:
            cur.execute("""SELECT JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.hp_mode')) AS hp_mode,
                JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.heat_forecast_model')) AS model
                FROM ems_gpt_core_events WHERE event_type='planner_consumption_batch'
                AND created_at >=%s AND created_at <=%s
                AND JSON_UNQUOTE(JSON_EXTRACT(payload_json,'$.run_id'))=%s
                ORDER BY created_at DESC LIMIT 1""",
                (batch["published_at"]-timedelta(hours=1),batch["published_at"],batch["run_id"]))
            info = cur.fetchone() or {}
            mode, model = info.get("hp_mode"), info.get("model")
        except Exception:
            pass
    expected=batch.get("expected_slots")
    if type(expected) is not int or not 1<=expected<=192 or len(rows)>expected:
        return dict(status="INVALID_GRID", steps=[])
    start = quarter_at(issued)
    seen = {}
    all_stamps=set()
    for row in rows:
        t = aware(row["slot_start_utc"]) if row.get("slot_start_utc") is not None else None
        if t is None or t != quarter_at(t) or t in all_stamps:
            return dict(status="INVALID_GRID", steps=[])
        all_stamps.add(t)
        # A quarter that has already started at publication is not a forecast.
        if issued <= t < start+192*Q:
            seen[t] = number(row["forecast_heat_pump_load_kwh"], 0, 7.5)
    return dict(status="OK", run_id=batch["run_id"], issued_at_utc=issued,
                mode=mode, model=model, is_co=mode in HEAT_MODES,
                expected_slots=max(len(seen),expected-(len(rows)-len(seen))),
                steps=[dict(slot_start_utc=t, core_kwh=v) for t,v in sorted(seen.items())])


def measured_co(store, at):
    """Actual CO EE — valid measured quarters only, including real zero."""
    end = quarter_at(at)
    values = {}
    for priority, rows in enumerate(store.operation_rows(end)):
        for row in rows:
            n = normalize(dict(row, source=LIVE_SOURCE) if priority==0 else row)
            t = n.quarter.start
            if end-timedelta(days=3)<=t<end and n.quarter.electric_kw is not None:
                values.setdefault(t,n.quarter.electric_kw/4)
    return [dict(slot_start_utc=t,actual_kwh=v) for t,v in sorted(values.items())]


def daily_balance(store, operation_power, at, zone):
    """Independent known sums from midnight, compared with previous local day.

    Both sources are read at quarter resolution. No invented hourly split.
    For the current day use the same quarter finalization lag as the
    operation archive; coverage is relative to elapsed finalized quarters.
    """
    today = aware(at).astimezone(zone).date()
    yesterday = today-timedelta(days=1)
    start, midnight = day_bounds(yesterday,zone)
    _, tomorrow = day_bounds(today,zone)
    end = max(midnight, min(tomorrow,quarter_at(at-Q)))
    co, op, sources = {}, {}, {}
    try:
        for i, rows in enumerate(store.operation_rows(end)):
            for row in rows:
                n = normalize(dict(row,source=LIVE_SOURCE) if i==0 else row)
                t = n.quarter.start
                if start<=t<end:
                    target = co.setdefault(t,{})
                    for key,v in (("co_electric_kwh",n.quarter.electric_kw),
                                  ("co_thermal_kwh",n.quarter.heat_kw)):
                        if v is not None:target.setdefault(key,v/4)
        sources["co"]="OK"
    except Exception:
        co={};sources["co"]="UNAVAILABLE"
    try:
        if operation_power is None or operation_power.archive is None:
            raise ValueError("archive unavailable")
        raw=operation_power.archive.read(start,end,15)
        for (eid,t),v in raw.items():
            for key,expected_eid in CHANNELS.items():
                if eid==expected_eid and start<=t<end:
                    op.setdefault(t,{})[key]=v
        sources["operation"]="OK"
    except Exception:
        op={};sources["operation"]="UNAVAILABLE"

    def period(day, a,b, full):
        expected=int((b-a)/Q)
        stamps=[a+i*Q for i in range(expected)]
        modes={}
        for mode, archive in (("co",co),("dhw",op),("cool",op)):
            energy=[archive.get(t,{}).get(mode+"_electric_kwh") for t in stamps]
            thermal=[archive.get(t,{}).get(mode+"_thermal_kwh") for t in stamps]
            ee=[v for v in energy if v is not None]
            th=[v for v in thermal if v is not None]
            e=fsum(ee) if ee else None
            h=fsum(th) if th else None
            modes[mode]=dict(ee_kwh=e,thermal_kwh=h,ee_slots=len(ee),thermal_slots=len(th),
                 efficiency=h/e if expected>0 and len(ee)==len(th)==expected and e>0 and h>=0 else None)
        return dict(local_day=day.isoformat(),start_utc=a,end_utc=b,closed=full,
                    expected_slots=expected,modes=modes)
    return dict(today=period(today,midnight,end,False),yesterday=period(yesterday,start,midnight,True),
                sources=sources,research_only=True,actuation=False)


def comparison(store, at, zone):
    try:
        core = published_core(store,at,zone)
    except Exception:
        core = dict(status="UNAVAILABLE", steps=[])
    # Freeze a fair reference at the newest A issue, rather than backfilling
    # historical targets with a Core plan published after the HP forecast.
    reference_a_id=None
    try:
        batch=store.latest_forecast_batch()
        origin=aware(batch["issued_at_utc"]) if batch and batch["model_kind"]==A_MODEL_KIND else None
        reference=published_core(store,origin,zone) if origin and aware(at)-timedelta(days=3)<=origin<=aware(at) else dict(status="NO_A",steps=[])
        reference_a_id=batch["forecast_id"] if origin else None
    except Exception:
        reference=dict(status="UNAVAILABLE",steps=[])
    try:
        actual = measured_co(store,at)
    except Exception:
        actual = []
    return dict(core=core,reference=reference,reference_a_forecast_id=reference_a_id,actual=actual,research_only=True,actuation=False)
