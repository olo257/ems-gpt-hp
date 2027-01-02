"""Isolated optional reader/calibrator, uses existing append-only thermal archive."""
from datetime import timedelta
from zoneinfo import ZoneInfo
from hashlib import sha256
from .learning_data import aware,quarter_at
from .multizone import CONTRACT,REVISION,read_temperatures,evaluate_zones,prepare_zone_inputs,SENSORS
from .thermal_radiation import GRACE,site_key
from .fireplace_detection import detect_fireplace,HISTORY_HOURS,LOOKBACK
from .data import SLOT
from .weather_shadow import dump,now

RETRY_QUARTERS = 24
RETRY_PROBE_INTERVAL = timedelta(hours=1)
ATTEMPT_INTERVAL = timedelta(minutes=15)
REJECTED_INTERVAL = timedelta(hours=6)


def input_coverage(start, end, prepared):
    # One bit per quarter in the qualification window, including interior gaps.
    flags = bytearray(((end - start) // SLOT + 7) // 8)
    for stamp, _, _, _, _, valid, heat in prepared:
        if valid and heat is not None:
            index = (stamp - start) // SLOT
            flags[index // 8] |= 1 << (index % 8)
    return flags


def recovered_quarters(latest, start, end, current):
    previous = latest["complete_input_coverage"]
    old_start = aware(previous["start_utc"])
    old_end = aware(latest["window_end_utc"])
    first = max(start, old_start)
    quarters = (min(end, old_end) - first) // SLOT
    if quarters <= 0:
        return 0
    # Align both bitmaps to the same start, then ignore quarters outside the overlap.
    old = int.from_bytes(bytes.fromhex(previous["quarters_hex"]), "little")
    before = old >> ((first - old_start) // SLOT)
    after = int.from_bytes(current, "little") >> ((first - start) // SLOT)
    overlap = (1 << quarters) - 1
    return (after & ~before & overlap).bit_count()


class MultiZoneWorker:
    def __init__(self,opts,history,store,status,stop,clock=now):
        self.opts,self.history,self.store,self.status,self.stop,self.clock=opts,history,store,status,stop,clock
        self.last_attempt=None
        self.last_probe=None

    def tick(self):
        opts=self.opts;settings=opts.multizone
        state={"research_only":True,"actuation":False,"geometry":settings.metadata(),"sensor_labels":dict(settings.labels),"checked_at_utc":self.clock()}
        if not (settings.enabled and opts.shared_temperature_from and opts.garage.enabled):
            self.status.update(multizone={**state,"state":"DISABLED"});return
        if self.status.get()["database"]!="CONNECTED":
            self.status.update(multizone={**state,"state":"WAITING_DATABASE"});return
        at=self.clock();end=quarter_at(at-GRACE);start=end-timedelta(days=opts.history_days)
        try:
            ids=settings.ids(opts.entities["room"],opts.garage.temperature_entity)
            # Thermal calibration waits for the satellite feed. Observational
            # detection needs no irradiance and uses newly closed quarters.
            detector_end=quarter_at(at-timedelta(minutes=1))
            detector_start=detector_end-timedelta(hours=HISTORY_HOURS)-LOOKBACK*SLOT
            all_measurements=read_temperatures(self.history.connection,ids,min(start,detector_start),max(end,detector_end))
            state["fireplace_detection"]=detect_fireplace(all_measurements,ids,settings,detector_end)
            # Raw Core rows may predate installation of a moved sensor;
            # never mistake its old location for garage temperature. Labels
            # are presentation-only and excluded from the calibration scope.
            garage_from=aware(opts.garage.from_utc)
            state["garage_from_utc"]=garage_from.isoformat()
            state["qualification_end_utc"]=end.isoformat()
            measurements={t:{e:v for e,v in r.items() if e!=ids[-1] or t>=garage_from}
                          for t,r in all_measurements.items() if start<=t<end}
            # Options.load already supplies a ZoneInfo; legacy callers may pass its key.
            tz=opts.timezone if isinstance(opts.timezone,ZoneInfo) else ZoneInfo(opts.timezone)
            daily={}
            for t,values in measurements.items():
                day=t.astimezone(tz).date().isoformat()
                daily[day]=daily.get(day,0)+int(all(e in values for e in ids))
            state["daily_complete_temperatures"]=daily
            complete=sum(all(e in x for e in ids) for x in measurements.values())
            coverage={k:sum(e in x for x in measurements.values()) for k,e in zip(SENSORS,ids)}
            state.update(complete_temperature_quarters=complete,coverage=coverage)
            if not (opts.thermal_calibration_enabled and opts.weather.enabled):
                self.status.update(multizone={**state,"state":"CALIBRATION_DISABLED"});return
            site=site_key(opts.weather)
            scope=sha256(dump([site,REVISION,ids,settings.geometry,settings.room_areas,opts.fireplace.metadata() if opts.fireplace.enabled else None,
                    opts.shared_temperature_from.isoformat(),garage_from.isoformat(),opts.entities["outdoor"]]).encode()).hexdigest()
            latest=self.store.latest(scope,contract=CONTRACT)
            due = latest is None or at - aware(latest["finished_at_utc"]) >= (
                timedelta(hours=opts.learning_interval_hours) if latest.get("accepted")
                else REJECTED_INTERVAL
            )
            probe = (latest is not None and latest.get("complete_input_coverage") is not None
                     and (self.last_probe is None or at - self.last_probe >= RETRY_PROBE_INTERVAL))
            can_attempt = self.last_attempt is None or at - self.last_attempt >= ATTEMPT_INTERVAL
            if (due or probe) and can_attempt:
                self.last_probe = at
                raw = self.history.quarters(end, opts.history_days, historical_temperature=True)
                radiation = self.store.radiation(site, start, end)
                minute_heat = self.store.minute_circuit(start, end)
                prepared = prepare_zone_inputs(raw, radiation, end, opts.history_days,
                                               minute_heat, measurements, ids)
                coverage = input_coverage(start, end, prepared)
                if due or recovered_quarters(latest, start, end, coverage) >= RETRY_QUARTERS:
                    self.last_attempt = at
                    self.status.update(multizone={**state,"state":"CALIBRATING","latest":latest})
                    inputs = {t: (v, sha256(dump([seconds, digest]).encode()).hexdigest())
                              for t, (v, seconds, digest) in radiation.items()}
                    report = evaluate_zones(raw, inputs, end, opts.history_days, minute_heat,
                                            measurements, ids, settings, opts.fireplace, opts.timezone,
                                            prepared=prepared)
                    report["complete_temperature_quarters"] = complete
                    report["complete_input_coverage"] = {
                        "start_utc": start.isoformat(), "quarters_hex": coverage.hex(),
                    }
                    if self.stop.is_set():return
                    self.store.append_run(scope,report,self.clock())
                    latest=self.store.latest(scope,contract=CONTRACT)
            self.status.update(multizone={**state,"state":"IDLE","latest":latest})
        except Exception:
            self.status.update(multizone={**state,"state":"UNAVAILABLE","error_code":"MULTIZONE_SQL_OR_INPUT_ERROR"})

    def loop(self):
        while not self.stop.is_set():
            self.tick();self.stop.wait(15*60)
