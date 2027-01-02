"""One read-only WebUI refresh, independent sources with explicit unavailable values."""
from datetime import timedelta
from .learning_data import hour_at
from .monitor_comparison import canonical_actuals, canonical_hourly, daily_balance, comparison, finalized_energy_end
from .research_reporting import execution_report
from .collector_monitor import snapshot as collectors

RANGES={24,48,168,720}


def snapshot(store,status,zone,at,hours,operation_power=None,shadow_store=None,weather_settings=None):
    if hours not in RANGES:raise ValueError("dashboard range")
    errors=[]
    def read(key,fn,fallback=None):
        try:return fn()
        except Exception:
            errors.append(key)
            return fallback
    s=status.view(at)
    s["data"]=None
    if s["database"]=="CONNECTED":
        s["data"]=read("overview",lambda:store.overview(zone,at))
        if s["data"] is None:s["database"]="READ_UNAVAILABLE"
    temp=read("temperatures",lambda:store.temperature_view(at,zone.key))
    if temp and temp.get("expected_quarters")==96 and s["data"] is not None:
        # After the entire 24h window is shared, both panels use the same
        # exact read (including failure); no second count can disagree.
        rc=s["data"].get("room_coverage") or {}
        channels=temp.get("channels",{})
        room=channels.get("room",{}).get("available")
        outdoor=channels.get("outdoor",{}).get("available")
        s["data"]["room_coverage"]={**rc,"start_utc":temp.get("window_start_utc"),
            "end_utc":temp.get("window_end_utc"),"expected_quarters":96,
            "available_quarters":room,"missing_quarters":channels.get("room",{}).get("missing"),
            "live_quarters":0,"recorder_quarters":0,"held_quarters":0,
            "shared_quarters":room,"shared_outdoor_quarters":outdoor,
            "shared_status":"AVAILABLE" if room is not None and outdoor is not None else "UNAVAILABLE",
            "schema_available":room is not None}
    instant=read("instant",lambda:operation_power.instant(at)) if operation_power is not None else None
    data=dict(contract="HP_DASHBOARD_V1",as_of_utc=at,status=s,temperatures=temp,instant=instant,
              forecast=None,shadow=None,comparison=None,balance=None,execution=None,history=[],operation_history=None,errors=errors)
    if s["database"]!="CONNECTED":
        data["collectors"]=collectors(at,s,temp)
        return data
    end=finalized_energy_end(at)
    chart_end=hour_at(end)
    chart_start=chart_end-timedelta(hours=hours)
    actuals=canonical_actuals(store,operation_power,min(end-timedelta(days=7),chart_start),end,with_recorded=True)
    co,op,sources=actuals
    errors.extend("energy_"+key for key,v in sources.items() if v!="OK")
    if temp and temp.get("status")=="UNAVAILABLE":errors.append("temperatures")
    data["energy_end_utc"]=end
    data["balance"]=read("balance",lambda:daily_balance(store,operation_power,at,zone,actuals=actuals))
    data["execution"]=read("execution",lambda:execution_report(store,operation_power,at,zone,
        actuals=actuals,shadow_store=shadow_store,shadow_site=getattr(weather_settings,"site_key",None)))
    data["forecast"]=read("forecast",store.forecast_view)
    batch=(data["forecast"] or {}).get("batch") or {}
    if batch.get("forecast_id")!=s.get("forecast_input_quality_batch_id") or not batch:
        s.pop("forecast_input_quality",None)
    if batch:s["forecast"]=batch.get("status",s["forecast"])
    data["comparison"]=read("comparison",lambda:comparison(store,at,zone,forecast=data["forecast"] or {},actuals=actuals))
    if shadow_store is not None and weather_settings is not None:
        data["shadow"]=read("shadow",lambda:{"latest":shadow_store.latest(weather_settings.site_key)})
        latest=(data["shadow"] or {}).get("latest") or {}
        meta=latest.get("metadata") or {}
        sh=s.get("model_shadow") or {}
        if meta.get("forecast_id")!=(sh.get("latest") or {}).get("forecast_id") or not meta:
            # Training/validation metrics may lag; do not attach previous
            # batch's input quality or modulation to this newly read batch.
            s["model_shadow"]={**sh,"latest":meta,"input_quality":None,"c_plus":None}
    # Temperatures remain their hourly archival observations. Energy and
    # defrost use the SAME quarter data as both daily tables.
    raw=read("history",lambda:store.hourly(chart_end,hours),[])
    temps={r["hour_start_utc"]: {k:r.get(k) for k in ("room_c","supply_c","outdoor_c")} for r in raw}
    rows=canonical_hourly(co,op,chart_start,chart_end)
    from .learning_data import aware
    temps={aware(k):v for k,v in temps.items()}
    for row in rows:row.update(temps.get(row["hour_start_utc"],{}))
    data["history"]=rows
    data["operation_history"]={"rows":rows,"start_utc":chart_start,"end_utc":chart_end,"sources":sources}
    data["collectors"]=collectors(at,s,temp,actuals,end,data["forecast"])
    return data
