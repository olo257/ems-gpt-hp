"""Read-only collector health from the same bounded dashboard snapshot.

A check time, a measurement interval and a confirmed write are distinct.
Unknown timings and coverage remain null, including after a worker restarts.
"""
from datetime import timedelta
from .learning_data import aware

Q = timedelta(minutes=15)
BAD = {"ERROR", "UNAVAILABLE", "RETRYING", "READ_ERROR", "WRITE_ERROR",
       "WAITING_SCHEMA", "WAITING_DB_PASSWORD", "READ_UNAVAILABLE", "SPOOL_ERROR",
       "MISSED_DEADLINE", "NO_VALID_NUMERIC", "FULL", "OUTAGE", "SCHEMA_OR_CONNECTION_ERROR"}
WAIT = {"WAITING", "STARTING", "NOT_CHECKED", "LOCATION_NOT_ENABLED", "LEGACY"}
WARN = {"GAPS", "GAPS_REMAIN", "BACKLOG", "PARTIAL", "PENDING", "HA_RETRYING", "STALE", "MONITOR_STALE"}


def stamp(v, at):
    if v is None:
        return None
    try:
        t = aware(v)
        return t if t <= at else None
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def count(v):
    return v if type(v) is int and v >= 0 else None


def snapshot(at, s, temp=None, actuals=None, energy_end=None, forecast=None):
    at = aware(at)
    rows = []
    def add(key, title, cadence, state=None, *, checked=None, latest=None, written=None,
            close=None, threshold=None, available=None, expected=None, pending=None,
            error=None, detail=None, warning=False, data_age=None, category=None):
        checked, latest, written, close = (stamp(x, at) for x in (checked, latest, written, close))
        available, expected, pending = map(count, (available, expected, pending))
        # Never claim freshness of an unavailable source, nor infer exact commit from a check.
        delay = (written-close).total_seconds() if close is not None and written is not None and written >= close else None
        age = (at-latest).total_seconds() if latest is not None else None
        if state == "DISABLED":
            health = "DISABLED"
        elif error or state in BAD:
            health = "ERROR"
        elif state in {"STALE", "MONITOR_STALE"} or (threshold is not None and checked is not None and (at-checked).total_seconds() > threshold):
            health = "WARNING"
            category = "CURRENT"
            detail = (detail + " · " if detail else "") + "Brak świeżej kontroli"
        elif data_age is not None and age is not None and age > data_age:
            health = "WARNING"
            category = "CURRENT"
            detail = (detail + " · " if detail else "") + "Najnowsze dane nieaktualne"
        elif state in WARN or warning or pending not in (None, 0) or (available is not None and expected is not None and available < expected):
            health = "WARNING"
            if state in {"HA_RETRYING", "BACKLOG", "PENDING"}:
                category = "CURRENT"
        elif state is None or state in WAIT or (checked is None and latest is None and written is None):
            health = "UNKNOWN"
        else:
            health = "OK"
        rows.append(dict(id=key,title=title,cadence=cadence,state=state,health=health,
                         checked_at_utc=checked,latest_at_utc=latest,last_write_utc=written,
                         delay_seconds=delay,age_seconds=age,available=available,expected=expected,
                         pending=pending,error=error,detail=detail,
                         category=(category or "CURRENT") if health=="WARNING" else health))
    c=s.get("continuity") or {}; out=s.get("outbox") or {}
    add("poll","Odczyt HASS","1 min",s.get("collector"),checked=s.get("last_poll_utc"),
        latest=s.get("last_success_utc"),threshold=180,data_age=180,error=s.get("last_error_code"),
        detail="Pominięte próby od uruchomienia: "+str(s.get("missed_minutes","—")))
    add("sql","Zapis minutowy SQL","co 2 s",s.get("writer"),checked=s.get("writer_checked_utc"),
        latest=s.get("last_written_minute_utc"),written=s.get("last_written_utc"),close=s.get("last_written_minute_utc"),
        available=c.get("written_minutes"),expected=c.get("expected_minutes"),pending=out.get("pending_minutes"),
        error=s.get("writer_error_code"),threshold=180,data_age=180,warning=out.get("status") in BAD,
        detail="Minuty ostatniej godziny · kolejka lokalna")
    add("continuity","Kontrola ciągłości","1 min",s.get("continuity_status"),checked=s.get("continuity_checked_utc"),
        latest=c.get("latest_minute_utc"),available=c.get("written_minutes"),expected=c.get("expected_minutes"),
        threshold=180,detail="Niepoprawne minuty CO: "+str(c.get("invalid_co_minutes","—")))
    core=s.get("core_minute_coverage") or {}
    missing=core.get("missing_minute_utc") or []
    # UTC timestamps are explicit and a bounded tail prevents a large display.
    last_missing=[stamp(v,at) for v in missing[-8:]]
    details="Core · 24 h zamknięte · brakujące: "+str(core.get("missing_minutes","—"))
    if last_missing:
        details+=" · ostatnie UTC: "+", ".join(v.strftime("%d.%m %H:%M") for v in last_missing if v)
    if core.get("duplicate_minutes"):
        details+=" · duplikaty: "+str(core["duplicate_minutes"])
    add("core_minute","Telemetria minutowa Core","1 min · zamknięte kwadranse",core.get("state"),
        checked=core.get("checked_at_utc"),latest=core.get("latest_minute_utc"),
        available=core.get("written_minutes"),expected=core.get("expected_minutes"),
        threshold=180,error=core.get("error"),
        warning=bool(core.get("duplicate_minutes") or core.get("invalid_rows")),detail=details,category=None if core.get("invalid_rows") else "HISTORY")
    rec=s.get("core_recorder_research_coverage") or {}
    for period,title in (("coverage_24h","Core · pokrycie badawcze 24 h"),("coverage_7d","Core · pokrycie badawcze 7 dni")):
        v=rec.get(period) or {}
        detail=("Kwadranse z pełnym pokryciem minut: live "+str(v.get("original_complete_quarters","—"))+
                " · uzupełnione Recorder "+str(v.get("shadow_completed_quarters","—"))+
                " · odzyskane minuty "+str(v.get("recovered_minutes","—"))+
                " · minuty live z NULL "+str(v.get("incomplete_live_minutes","—"))+
                " (odzyskane "+str(v.get("recovered_incomplete_live_minutes","—"))+")"+
                " · niejednoznaczne minuty "+str(v.get("duplicate_minutes","—"))+
                " · pokrycie źródła, kwalifikacja ekonomiczna osobno")
        add("core_recorder_"+period,title,"5 min · shadow",rec.get("state"),
            checked=rec.get("checked_at_utc"),available=v.get("research_complete_quarters"),
            expected=v.get("expected_quarters"),pending=v.get("unresolved_quarters"),
            threshold=600,error=rec.get("error"),warning=bool(rec.get("invalid_rows")),detail=detail,category=None if rec.get("invalid_rows") else "HISTORY")
    data=s.get("data") or {}; slot=data.get("latest_slot") or {}; catch=s.get("catchup") or {}
    add("rollup","Agregaty 15 min / godzina / doba","1 min",s.get("research"),
        checked=s.get("research_checked_utc"),latest=slot.get("slot_start_utc"),written=slot.get("updated_at_utc"),
        close=stamp(slot.get("slot_start_utc"),at)+Q if stamp(slot.get("slot_start_utc"),at) else None,
        warning=catch.get("caught_up") is False,threshold=180,error=s.get("research_error_code"),
        detail="Agregacja nad zatwierdzonymi minutami")
    for key,title,cadence,limit in (("recovery","Odzysk historii HA","15 min",1800),
                                   ("recent_recovery","Odzysk ostatnich luk HA","5 min",600),
                                   ("room_recovery","Odzysk temperatur","15 min",1800)):
        add(key,title,cadence,s.get(key),checked=s.get(key+"_checked_utc"),
            threshold=limit,pending=s.get(key+"_windows_pending",s.get(key+"_pending")),
            error=s.get(key+"_error_code"),warning=bool(s.get(key+"_unrecoverable")),
            detail="Nieodtworzone: "+str(s.get(key+"_unrecoverable","—")))
    temp=temp or {}
    for key,title in (("room","Salon · Core"),("outdoor","Ogród · Core")):
        v=(temp.get("channels") or {}).get(key) or {}; last=v.get("latest") or {}; t=stamp(last.get("slot_start_utc"),at)
        add("temp_"+key,title,"15 min + 2 min",temp.get("status"),
            checked=temp.get("checked_at_utc"),latest=t,written=last.get("recorded_at_utc"),
            close=t+Q if t else None,available=v.get("available"),expected=v.get("expected"),
            data_age=32*60,detail="24 h · historyczne opóźnione: "+str(v.get("late","—")),category="HISTORY")
    gaps=[]
    # Exactly the same canonical window and channels as execution/balance, independent of graph range.
    co,op,sources=actuals if actuals is not None else ({},{},{})
    for key,title,archive,source in (
        ("co_electric_kwh","CO · energia elektryczna",co,"co"),
        ("co_thermal_kwh","CO · energia cieplna",co,"co"),
        ("defrost_minutes","Odszranianie · minuty",co,"co"),
        ("dhw_electric_kwh","CWU · energia elektryczna",op,"operation"),
        ("dhw_thermal_kwh","CWU · energia cieplna",op,"operation"),
        ("cool_electric_kwh","Chłodzenie · energia elektryczna",op,"operation"),
        ("cool_thermal_kwh","Chłodzenie · energia chłodnicza",op,"operation")):
        ok=sources.get(source)=="OK" and energy_end is not None
        t=None; n=None; exp=None; w=None
        if ok:
            exp=96
            start=energy_end-timedelta(hours=24)
            points=[start+i*Q for i in range(exp)]
            good=[p for p in points if archive.get(p,{}).get(key) is not None]
            n=len(good); t=good[-1] if good else None
            if t is not None:w=archive[t].get(key+"_recorded_at")
            if key=="defrost_minutes":
                gaps=[dict(slot_start_utc=p,reason=archive.get(p,{}).get("defrost_gap_reason","NO_LIVE_EVIDENCE"))
                      for p in points if p not in good]
        worker=s.get("operation_recovery") or {}
        add(key,title,"15 min + 15 min",("OK" if ok else "UNAVAILABLE"),
            checked=worker.get("checked_at_utc") if source=="operation" else s.get("research_checked_utc"),
            latest=t,written=w,close=t+Q if t else None,available=n,expected=exp,
            data_age=46*60,error=worker.get("error_code") if source=="operation" else s.get("research_error_code"),
            detail="24 h · pełne próbki live" if key=="defrost_minutes" else "24 h · kanoniczne kwadranse",
            category="HISTORY" if t is not None and energy_end is not None and t==energy_end-Q else None)
    opstate=s.get("operation_recovery") or {}
    add("operation_recovery","Odzysk CWU / chłodzenia","1 min",opstate.get("state"),
        checked=opstate.get("checked_at_utc"),threshold=180,
        detail="Zapisane od startu: "+str(opstate.get("inserted_quarters","—"))+" kw. / "+str(opstate.get("inserted_hours","—"))+" godz.")
    g=s.get("garage_thermal") or {}
    for key,title in (("temperature","Garaż · temperatura"),("humidity","Garaż · wilgotność")):
        last=(g.get("latest_values") or {}).get(key) or {}
        add("garage_"+key,title,"15 min + 5 min",g.get("state"),checked=g.get("checked_at_utc"),
            latest=last.get("slot_start_utc"),written=last.get("recorded_at_utc"),
            close=stamp(last.get("slot_start_utc"),at)+Q if stamp(last.get("slot_start_utc"),at) else None,
            available=g.get(key+"_quarters"),expected=g.get("expected_quarters"),threshold=1800,data_age=36*60,
            error=g.get("error_code"),detail="Od aktywacji")
    w=s.get("weather_shadow") or {}; last=w.get("latest") or {}; wh=w.get("interval_hours")
    add("weather","Open-Meteo · prognozy",str(wh or "—")+" h",w.get("state"),latest=last.get("received_at_utc"),
        written=last.get("archived_at_utc"),close=last.get("received_at_utc"),error=w.get("error_code"),
        data_age=(wh+1)*3600 if type(wh) is int else None,
        detail="Partie: "+str(w.get("snapshots","—")))
    th=s.get("thermal_calibration") or {}; tr=th.get("latest") or {}
    add("radiation","Promieniowanie · satelita","6 h + 3 h dostępności",th.get("state"),
        checked=th.get("checked_at_utc"),latest=th.get("radiation_last_slot_utc"),written=th.get("radiation_last_write_utc"),
        close=stamp(th.get("radiation_last_slot_utc"),at)+Q if stamp(th.get("radiation_last_slot_utc"),at) else None,available=th.get("radiation_quarters"),expected=th.get("expected_quarters"),threshold=1800,
        error=th.get("archive_error") or th.get("error_code"),category="HISTORY",
        detail="Archiwum · zwłoka dostawcy jest oczekiwana · luki historyczne: "+str(th.get("radiation_historical_missing","—"))+
        " · ostatnia próba odzysku: "+str(th.get("radiation_retry_result","—")))
    add("thermal","Kalibracja termiczna","cykl uczenia",th.get("state"),checked=th.get("checked_at_utc"),
        written=tr.get("finished_at_utc"),threshold=1800,error=th.get("error_code"),
        warning=tr.get("accepted") is False,category="RESEARCH",
        detail=" · ".join(filter(None,[tr.get("status"),
            ("Pary: "+str(tr["training_pairs"])+" / "+str((tr.get("thresholds") or {}).get("training_pairs","—"))) if type(tr.get("training_pairs")) is int else None,
            ", ".join(str(k)+": "+str(v) for k,v in sorted((tr.get("fit_diagnostics") or {}).items()))])))
    ref=s.get("thermal_reference_v2") or {}; rr=ref.get("latest") or {}
    if ref:
        add("thermal_reference_v2","Model referencyjny domu V2","cykl uczenia · shadow",ref.get("state"),
            checked=ref.get("checked_at_utc"),written=rr.get("finished_at_utc"),threshold=1800,
            error=ref.get("error_code"),category="RESEARCH",warning=not rr.get("thresholds_met",False),
            detail=" · ".join(filter(None,[rr.get("status"),"Pary oceny: "+str(rr.get("evaluation_pairs","—"))+" / "+str((ref.get("thresholds") or {}).get("evaluation_pairs","—"))])))
    run=data.get("latest_run") or {}; fb=(forecast or {}).get("batch") or {}
    add("learning","Uczenie i COP","cykl uczenia",s.get("learning"),checked=s.get("research_checked_utc"),
        written=run.get("finished_at_utc"),error=s.get("research_error_code"),detail=run.get("status"))
    add("forecast","Prognoza CO A","cykl prognozy",s.get("forecast"),checked=s.get("research_checked_utc"),
        latest=fb.get("issued_at_utc"),written=s.get("forecast_write_utc") if fb.get("issued_at_utc") and stamp(s.get("forecast_write_origin_utc"),at)==stamp(fb.get("issued_at_utc"),at) else None,error=s.get("research_error_code"),
        warning=bool(fb and fb.get("status")!="RESEARCH_COMPLETE"),detail=fb.get("status"))
    sh=s.get("model_shadow") or {}; sl=sh.get("latest") or {}
    add("shadow","Prognozy B / C / C+","po emisji A",sh.get("state"),checked=sh.get("checked_at_utc"),
        latest=sl.get("origin_utc"),written=sl.get("finished_at_utc"),error=sh.get("error_code"),
        warning=bool(sl and sl.get("status")!="RESEARCH_COMPLETE"),category="RESEARCH",
        detail=" · ".join(filter(None,[sl.get("reason") or sl.get("status"),
            "B/C: brakujące kwalifikujące się dni: "+str((sh.get("readiness") or {}).get("bc_missing_issue_days","—")),
            "C+: brakujące dni: "+str((sh.get("readiness") or {}).get("c_plus_missing_issue_days","—"))])))
    a=s.get("core_replay_archive") or {}
    add("trace_archive","Archiwum śladów Core","5 min / 1 min zaległości",a.get("state"),
        checked=a.get("checked_at_utc"),written=a.get("last_archived_utc"),pending=a.get("pending"),threshold=660,
        error=a.get("error_code"),warning=bool(a.get("oversized_pending")),detail="Archiwum: "+str(a.get("archived","—")))
    a=s.get("core_trace_audit") or {}; la=a.get("latest") or {}
    add("audit","Audyt śladu Core","cykl kontrolny",a.get("state"),checked=a.get("checked_at_utc"),
        latest=la.get("archived_at_utc"),available=a.get("checked"),expected=a.get("expected"),
        error=a.get("error_code") or la.get("error_code") or ("ARCHIVE_INTEGRITY" if la.get("outcome")=="INTEGRITY_ERROR" or (a.get("outcomes") or {}).get("INTEGRITY_ERROR") else None),
        warning=la.get("outcome") in {"VIOLATION","INCOMPLETE_EVIDENCE"} or bool((a.get("outcomes") or {}).get("VIOLATION")) or bool((a.get("outcomes") or {}).get("INCOMPLETE_EVIDENCE")),
        category="PROGRESS" if a.get("state")=="SCANNING" and la.get("outcome") not in {"VIOLATION","INCOMPLETE_EVIDENCE"} and not any((a.get("outcomes") or {}).get(k) for k in ("VIOLATION","INCOMPLETE_EVIDENCE","INTEGRITY_ERROR")) else None,
        detail=" · ".join(filter(None,[la.get("publication"),a.get("state"),
            "Wyniki: "+", ".join(str(k)+": "+str(v) for k,v in sorted((a.get("outcomes") or {}).items()))])))
    er=s.get("core_economic_replay") or {}
    add("replay","Niezależny replay Core","po nowym śladzie",
        "DISABLED" if er.get("reason")=="UNSUPPORTED_RUNTIME" else er.get("state"),
        checked=er.get("checked_at_utc"),latest=er.get("archived_at_utc"),detail=er.get("reason") or er.get("state"))
    ec=s.get("core_settlement") or {}; el=ec.get("latest") or {}; cov=ec.get("coverage_168h") or {}; t=stamp(el.get("slot_start_utc"),at)
    reasons=ec.get("rejection_reasons") or {}
    add("settlement","Rozliczenia Core","1 min + 5 min bufora",ec.get("state"),
        checked=ec.get("checked_at_utc"),latest=t,written=el.get("archived_at_utc"),close=t+Q if t else None,
        available=cov.get("archived_slots"),expected=cov.get("expected_slots"),pending=(ec.get("recovery_queue") or {}).get("due_slots",cov.get("pending_slots")),threshold=180,
        error=ec.get("reason") if ec.get("state")=="RETRYING" else None,
        warning=bool(cov.get("rejected_slots")),category="HISTORY" if cov.get("pending_slots")==0 else None,detail="7 dni · odrzucone: "+str(cov.get("rejected_slots","—"))+
        " · trwałe / tymczasowe: "+str(cov.get("permanent_rejected_slots","—"))+" / "+str(cov.get("temporary_rejected_slots","—"))+
        " · kolejka odzysku: "+str((ec.get("recovery_queue") or {}).get("due_slots","—"))+
        (" · checkpoint: "+str(ec["checkpoint_state"]) if ec.get("checkpoint_state") else "")+
        (" · "+", ".join(str(k)+": "+str(v) for k,v in sorted(reasons.items())) if reasons else ""))
    an=s.get("core_settlement_analysis") or {}
    add("analysis","Analiza ekonomiczna","cykl kontrolny",an.get("state"),checked=an.get("checked_at_utc"),
        available=an.get("accepted_slots"),expected=an.get("expected_slots"),error=an.get("reason") if an.get("state")=="UNAVAILABLE" else None,
        detail="7 dni · odczyt, nie zapis",category="HISTORY")
    # Different source windows: do not subtract or combine their counters.
    comparison={"strict": {"available":count(cov.get("archived_slots")),"expected":count(cov.get("expected_slots")),
                            "checked_at_utc":stamp(ec.get("checked_at_utc"),at)},
                "research": {k:count((rec.get("coverage_7d") or {}).get(k)) for k in
                             ("original_complete_quarters","shadow_completed_quarters","research_complete_quarters","expected_quarters")},
                "research_checked_at_utc":stamp(rec.get("checked_at_utc"),at)}
    return dict(contract="HP_COLLECTOR_MONITOR_V1",as_of_utc=at,actuation=False,rows=rows,defrost_gaps=gaps,
                settlement_coverage=comparison)
