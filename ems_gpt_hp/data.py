"""Strict offline interchange. All timestamps are explicit UTC quarters."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import csv
import math
from pathlib import Path
from .physics import Weather, bounded

SLOT = timedelta(minutes=15)
MODES = frozenset(("HEAT", "IDLE", "DHW", "DEFROST", "UNKNOWN"))


def utc_slot(value: str | datetime) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp: explicit UTC offset required")
    value = value.astimezone(timezone.utc)
    if value.minute % 15 or value.second or value.microsecond:
        raise ValueError("timestamp: must be a quarter-hour boundary")
    return value


def scalar(value):
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    if isinstance(value, bool):
        raise ValueError("boolean is not a measurement")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("nonfinite data")
    return value


@dataclass(frozen=True)
class Observation:
    start: datetime
    room_c: float | None
    water_c: float | None
    outdoor_c: float | None
    wind_kmh: float | None
    irradiance_wm2: float | None
    heat_into_water_kw: float | None
    electric_kw: float | None
    mode: str

    def __post_init__(self):
        object.__setattr__(self, "start", utc_slot(self.start))
        if self.mode not in MODES:
            raise ValueError("unknown mode code")
        for key, lo, hi in (
            ("room_c", -5, 55), ("water_c", 0, 85), ("outdoor_c", -50, 55),
            ("wind_kmh", 0, 150), ("irradiance_wm2", 0, 1600),
            ("heat_into_water_kw", -20, 30), ("electric_kw", 0, 30),
        ):
            val = getattr(self, key)
            if val is not None:
                bounded(key, val, lo, hi)
        if self.mode == "HEAT" and self.heat_into_water_kw is not None and self.heat_into_water_kw < 0:
            raise ValueError("HEAT cannot have negative heat")
        if self.mode == "IDLE" and self.heat_into_water_kw not in (0, None):
            raise ValueError("IDLE heat must be zero or missing")

    @property
    def weather(self):
        if None in (self.outdoor_c, self.wind_kmh, self.irradiance_wm2):
            return None
        return Weather(self.outdoor_c, self.wind_kmh, self.irradiance_wm2)


@dataclass(frozen=True)
class ForecastInput:
    start: datetime
    outdoor_c: float
    wind_kmh: float
    irradiance_wm2: float
    heat_into_water_kw: float
    mode: str
    electric_override_kw: float | None = None

    def __post_init__(self):
        object.__setattr__(self, "start", utc_slot(self.start))
        _ = self.weather
        if self.mode not in MODES - {"UNKNOWN"}:
            raise ValueError("forecast mode must be known")
        bounded("heat_into_water_kw", self.heat_into_water_kw, -20, 30)
        if self.mode == "HEAT" and self.heat_into_water_kw <= 0:
            raise ValueError("HEAT must have positive thermal power")
        if self.mode in ("IDLE", "DHW") and self.heat_into_water_kw != 0:
            raise ValueError("IDLE/DHW must supply zero house-water heat")
        if self.mode == "DEFROST" and self.heat_into_water_kw > 0:
            raise ValueError("DEFROST heat into house-water must not be positive")
        if self.electric_override_kw is not None:
            bounded("electric_override_kw", self.electric_override_kw, 0, 30)
            if self.mode == "HEAT" and self.electric_override_kw == 0:
                raise ValueError("positive heat cannot have zero electric input")

    @property
    def weather(self):
        return Weather(self.outdoor_c, self.wind_kmh, self.irradiance_wm2)


def _read(path, cls):
    fields = cls.__dataclass_fields__
    result = []
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("CSV missing/duplicate header")
        required = set(fields) - {"electric_override_kw"}
        if not required <= set(reader.fieldnames):
            raise ValueError(f"CSV missing columns: {sorted(required-set(reader.fieldnames))}")
        for line_no, row in enumerate(reader, 2):
            try:
                vals = {}
                for key in fields:
                    v = row.get(key)
                    vals[key] = v.strip().upper() if key == "mode" and v else v if key == "start" else scalar(v)
                result.append(cls(**vals))
            except (TypeError, ValueError, AttributeError) as e:
                raise ValueError(f"CSV line {line_no}: {e}") from e
    validate_sequence(result)
    return result


def read_history(path):
    return _read(path, Observation)


def read_forecast(path):
    rows = _read(path, ForecastInput)
    validate_sequence(rows, contiguous=True, max_slots=192)
    return rows


def validate_sequence(rows, *, contiguous=False, max_slots=None):
    if not rows or (max_slots is not None and len(rows) > max_slots):
        raise ValueError("empty input or horizon exceeds 48h")
    for a, b in zip(rows, rows[1:]):
        if b.start <= a.start:
            raise ValueError("timestamps must be strictly increasing and unique")
        if contiguous and b.start - a.start != SLOT:
            raise ValueError("forecast has gap; no interpolation allowed")


def complete_pair(a: Observation, b: Observation) -> bool:
    return (b.start - a.start == SLOT
            and a.mode in ("HEAT", "IDLE")
            and a.weather is not None
            and None not in (a.room_c, a.water_c, b.room_c, b.water_c, a.heat_into_water_kw))
