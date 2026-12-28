"""Open-Meteo live forecast vintages. MariaDB append-only, never used for control.

Receipt time is measured locally after reading the complete HTTP body. The
stitched forecast endpoint does not expose a trustworthy model run timestamp.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import base64
import json
import math
import os
from pathlib import Path
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .learning_store import Store

UTC = timezone.utc
SLOT = timedelta(minutes=15)
HOURS = 60
SLOTS = HOURS * 4
MAX_BODY = 512 * 1024
PROVIDER = "open-meteo"
MODEL = "icon_eu"
ENDPOINT = "https://api.open-meteo.com/v1/forecast"
FIELDS = ("temperature_2m", "relative_humidity_2m", "shortwave_radiation", "wind_speed_10m")
UNITS = ("°C", "%", "W/m²", "m/s")
BOUNDS = ((-70, 70), (0, 100), (0, 1500), (0, 100))
BATCH = "ems_gpt_hp_weather_batches"
SLOT_TABLE = "ems_gpt_hp_weather_slots"
META = "snapshot_id,site_key,provider,model,requested_at_utc,received_at_utc,archived_at_utc,provider_issued_at_utc,model_run_at_utc,valid_from_utc,valid_to_utc,slot_count,raw_sha256,normalization_version"


def utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("explicit UTC instant required")
    return value.astimezone(UTC)


def sql(value):
    return utc(value).replace(tzinfo=None)


def read_utc(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else utc(value)


def now():
    return datetime.now(UTC)


def dump(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def number(value, lower, upper):
    if type(value) not in (int, float) or not math.isfinite(value) or not lower <= value <= upper:
        raise ValueError("invalid weather value")
    return float(value)


@dataclass(frozen=True)
class WeatherSettings:
    enabled: bool = True
    latitude: float = 52.23  # Warsaw public reference grid, not a household coordinate
    longitude: float = 21.01
    interval_hours: int = 3

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.interval_hours) is not int or not 1 <= self.interval_hours <= 6:
            raise ValueError("invalid weather scheduling option")
        object.__setattr__(self, "latitude", number(self.latitude, -90, 90))
        object.__setattr__(self, "longitude", number(self.longitude, -180, 180))

    @classmethod
    def load(cls, raw):
        return cls(raw.get("weather_shadow_enabled", True), raw.get("weather_latitude", 52.23),
                   raw.get("weather_longitude", 21.01), raw.get("weather_interval_hours", 3))

    def params(self):
        return dict(latitude=self.latitude, longitude=self.longitude, hourly=",".join(FIELDS),
                    models=MODEL, timezone="GMT", timeformat="unixtime", wind_speed_unit="ms",
                    temperature_unit="celsius", forecast_days=4)

    @property
    def site_key(self):
        return sha256(dump(self.params()).encode()).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    settings: WeatherSettings
    requested: datetime
    received: datetime
    raw: bytes
    rows: tuple

    @property
    def raw_sha(self):
        return sha256(self.raw).hexdigest()

    @property
    def id(self):
        return sha256(dump([self.settings.site_key, self.requested.isoformat(),
                            self.received.isoformat(), self.raw_sha, 1]).encode()).hexdigest()

    @property
    def start(self):
        return self.rows[0][0]

    @property
    def end(self):
        return self.rows[-1][0] + SLOT

    @classmethod
    def parse(cls, settings, requested, received, raw):
        requested, received = utc(requested), utc(received)
        if received < requested or type(raw) is not bytes or not 0 < len(raw) <= MAX_BODY:
            raise ValueError("invalid forecast envelope")
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict) or type(payload.get("utc_offset_seconds")) is not int or payload["utc_offset_seconds"] != 0:
            raise ValueError("non-UTC forecast")
        # Units and continuous source grid are mandatory. Never reinterpret nulls as zeros.
        units, hourly = payload["hourly_units"], payload["hourly"]
        if units.get("time") != "unixtime" or any(units.get(k) != u for k, u in zip(FIELDS, UNITS)):
            raise ValueError("unexpected forecast units")
        times = hourly["time"]
        if not isinstance(times, list) or not 2 <= len(times) <= 192 or any(type(t) is not int or t % 3600 for t in times) or any(b-a != 3600 for a,b in zip(times,times[1:])):
            raise ValueError("non-continuous hourly UTC grid")
        if any(not isinstance(hourly[k], list) or len(hourly[k]) != len(times) for k in FIELDS):
            raise ValueError("incomplete hourly arrays")
        first = received.replace(minute=received.minute//15*15, second=0, microsecond=0)
        if first < received:
            first += SLOT
        out = []
        for i in range(SLOTS):
            t = first + i*SLOT
            sec = int(t.timestamp())
            index, rem = divmod(sec-times[0], 3600)
            if index < 0 or index+1 >= len(times):
                raise ValueError("insufficient forecast horizon")
            def value(k, j):
                return number(hourly[FIELDS[k]][j], *BOUNDS[k])
            def interpolate(k):
                a = value(k, index)
                return a if not rem else a+(value(k,index+1)-a)*(rem/3600)
            # Radiation at the NEXT hourly timestamp is the mean over the hour
            # containing this quarter. Repeating the mean preserves hourly energy.
            out.append((t, interpolate(0), interpolate(1), value(2,index+1), interpolate(3)))
        return cls(settings, requested, received, raw, tuple(out))


class OpenMeteo:
    def __init__(self, clock=now, opener=urlopen):
        self.clock, self.opener = clock, opener

    def fetch(self, settings):
        req = Request(ENDPOINT+"?"+urlencode(settings.params()),
                      headers={"Accept":"application/json", "User-Agent":"EMS-GPT-HP/0.5.4"})
        requested = self.clock()
        with self.opener(req, timeout=15) as response:
            # Do not accept redirects to a different origin, nor oversized replies.
            if response.geturl().split("?",1)[0] != ENDPOINT or response.status != 200:
                raise ValueError("unexpected provider response")
            raw = response.read(MAX_BODY+1)
            received = self.clock()
        return Snapshot.parse(settings, requested, received, raw)


class WeatherStore(Store):
    """Two fixed HP-owned tables; each complete vintage is one transaction."""
    def summary(self, settings):
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT snapshot_id FROM {SLOT_TABLE} LIMIT 0")
            cur.execute(f"SELECT COUNT(*) AS n FROM {BATCH} WHERE site_key=%s", (settings.site_key,))
            count = cur.fetchone()["n"]
            cur.execute(f"SELECT {META} FROM {BATCH} WHERE site_key=%s ORDER BY received_at_utc DESC LIMIT 1", (settings.site_key,))
            return count, cur.fetchone()

    def append(self, snapshot):
        # A retry after ambiguous commit is idempotent, not an UPDATE/REPLACE.
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT raw_sha256,slot_count FROM {BATCH} WHERE snapshot_id=%s", (snapshot.id,))
            existing = cur.fetchone()
            if existing:
                cur.execute(f"SELECT COUNT(*) AS n FROM {SLOT_TABLE} WHERE snapshot_id=%s", (snapshot.id,))
                if existing["raw_sha256"] != snapshot.raw_sha or existing["slot_count"] != SLOTS or cur.fetchone()["n"] != SLOTS:
                    raise ValueError("incomplete or conflicting archive identity")
                return False
            cur.execute(f"""INSERT INTO {BATCH} (snapshot_id,site_key,provider,model,requested_at_utc,
                received_at_utc,valid_from_utc,valid_to_utc,slot_count,raw_sha256,request_json,raw_response,normalization_version)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (snapshot.id,snapshot.settings.site_key,PROVIDER,MODEL,sql(snapshot.requested),sql(snapshot.received),
                 sql(snapshot.start),sql(snapshot.end),SLOTS,snapshot.raw_sha,dump(snapshot.settings.params()),snapshot.raw,1))
            cur.executemany(f"INSERT INTO {SLOT_TABLE} (snapshot_id,slot_start_utc,temperature_c,humidity_pct,irradiance_w_m2,wind_m_s) VALUES (%s,%s,%s,%s,%s,%s)",
                            [(snapshot.id,sql(t),a,b,c,d) for t,a,b,c,d in snapshot.rows])
        return True

    def select_as_of(self, settings, origin, max_age_hours=12, *, decision_at=None, snapshot_id=None):
        origin = utc(origin)
        if origin.minute%15 or origin.second or origin.microsecond or not 0 < max_age_hours <= 12:
            raise ValueError("invalid as-of origin or freshness")
        if decision_at is not None:
            decision_at=utc(decision_at)
            if not origin<=decision_at<origin+SLOT:raise ValueError("invalid decision cutoff")
        if snapshot_id is not None and not re.fullmatch(r"[a-f0-9]{64}",snapshot_id):
            raise ValueError("invalid pinned snapshot")
        available_clause=" AND archived_at_utc<=%s" if decision_at is not None else ""
        if snapshot_id is not None:available_clause+=" AND snapshot_id=%s"
        end = origin+timedelta(hours=48)
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"""SELECT {META} FROM {BATCH} WHERE site_key=%s AND received_at_utc<=%s AND received_at_utc>=%s
                AND valid_from_utc<=%s AND valid_to_utc>=%s{available_clause} ORDER BY received_at_utc DESC,snapshot_id DESC LIMIT 1""",
                (settings.site_key,sql(origin),sql(origin-timedelta(hours=max_age_hours)),sql(origin),sql(end),*((sql(decision_at),) if decision_at is not None else ()),*((snapshot_id,) if snapshot_id is not None else ())))
            meta = cur.fetchone()
            if not meta:
                return None
            cur.execute(f"SELECT slot_start_utc,temperature_c,humidity_pct,irradiance_w_m2,wind_m_s FROM {SLOT_TABLE} WHERE snapshot_id=%s AND slot_start_utc>=%s AND slot_start_utc<%s ORDER BY slot_start_utc", (meta["snapshot_id"],sql(origin),sql(end)))
            rows=cur.fetchall()
            if len(rows)!=192 or any(read_utc(row["slot_start_utc"])!=origin+i*SLOT for i,row in enumerate(rows)):
                raise ValueError("archive grid integrity failure")
            return meta, rows

    def snapshot(self, snapshot_id):
        if not re.fullmatch(r"[a-f0-9]{64}", snapshot_id):
            raise ValueError("invalid snapshot id")
        with self.connection() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {META},request_json,raw_response FROM {BATCH} WHERE snapshot_id=%s", (snapshot_id,))
            meta = cur.fetchone()
            if not meta:
                return None
            raw = meta.pop("raw_response")
            if sha256(raw).hexdigest()!=meta["raw_sha256"]:
                raise ValueError("archive hash mismatch")
            meta["request"]=json.loads(meta.pop("request_json"))
            cur.execute(f"SELECT slot_start_utc,temperature_c,humidity_pct,irradiance_w_m2,wind_m_s FROM {SLOT_TABLE} WHERE snapshot_id=%s ORDER BY slot_start_utc", (snapshot_id,))
            return {"metadata":meta,"raw_response_base64":base64.b64encode(raw).decode(),"slots":cur.fetchall()}


class Pending:
    """One bounded crash-safe handoff file, not a second archive or database."""
    def __init__(self, path="/data/weather-shadow-pending.json"):
        self.path=Path(path)

    def read(self):
        try:
            with self.path.open("rb") as f:
                data=f.read(MAX_BODY*2+4096)
        except FileNotFoundError:
            return None
        p=json.loads(data)
        snapshot=Snapshot.parse(WeatherSettings(**p["settings"]),datetime.fromisoformat(p["requested"]),
                                datetime.fromisoformat(p["received"]),base64.b64decode(p["raw"],validate=True))
        if snapshot.id!=p["id"]:
            raise ValueError("pending archive checksum mismatch")
        return snapshot

    def write(self, snapshot):
        from dataclasses import asdict
        data=dump(dict(settings=asdict(snapshot.settings),requested=snapshot.requested.isoformat(),
                       received=snapshot.received.isoformat(),raw=base64.b64encode(snapshot.raw).decode(),id=snapshot.id))
        temp=self.path.with_suffix(".tmp")
        with temp.open("w",encoding="utf-8") as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(temp,self.path)
        self.sync()

    def sync(self):
        fd=os.open(self.path.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)

    def clear(self):
        self.path.unlink(missing_ok=True)
        self.sync()


class WeatherWorker:
    def __init__(self, settings, store, status, stop, *, clock=now, provider=None, pending=None):
        self.settings,self.store,self.status,self.stop=settings,store,status,stop
        self.clock,self.provider,self.pending=clock,provider or OpenMeteo(clock),pending or Pending()
        self.next=None
        self.info={"state":"WAITING","provider":PROVIDER,"model":MODEL,"interval_hours":settings.interval_hours,
                   "shadow_only":True,"snapshots":None,"latest":None,"error_code":None,"next_attempt_utc":None}
        self.publish()

    def publish(self, **kw):
        self.info.update(kw)
        self.status.update(weather_shadow=dict(self.info))

    def tick(self):
        t=utc(self.clock())
        if not self.settings.enabled:
            self.publish(state="DISABLED");return
        if self.next is not None and t<self.next:
            return
        self.next=t+timedelta(minutes=15)
        stage="PENDING_FILE"
        try:
            p=self.pending.read()
            stage="MARIADB"
            if p is not None:
                self.store.append(p)
                stage="PENDING_FILE";self.pending.clear()
            stage="MARIADB"
            count, latest=self.store.summary(self.settings)
            self.publish(snapshots=count,latest=latest)
            if latest:
                due=read_utc(latest["received_at_utc"])+timedelta(hours=self.settings.interval_hours)
                if t<due:
                    self.next=due;self.publish(state="IDLE",error_code=None,next_attempt_utc=due);return
            self.publish(state="FETCHING",last_attempt_utc=t,error_code=None)
            stage="OPEN_METEO"
            p=self.provider.fetch(self.settings)
            stage="PENDING_FILE";self.pending.write(p)
            stage="MARIADB";self.store.append(p)
            stage="PENDING_FILE";self.pending.clear()
            stage="MARIADB";count,latest=self.store.summary(self.settings)
            self.next=p.received+timedelta(hours=self.settings.interval_hours)
            self.publish(state="IDLE",snapshots=count,latest=latest,error_code=None,next_attempt_utc=self.next)
        except Exception:
            # Never log coordinates, credentials, response or untrusted HTTP errors.
            self.publish(state="RETRYING",error_code=stage+"_ERROR",next_attempt_utc=self.next)

    def loop(self):
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(30)
