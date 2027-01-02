"""Shared thermal inputs and unchanged acceptance thresholds for house research."""
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from math import exp
from .data import SLOT
from .learning_data import aware

DT = .25
TAUS = (.5, 1., 2., 3., 4., 6.)  # unchanged two-zone model grid
HOUSE_TAUS = tuple(i / 2 for i in range(1, 13))
HOUSE_ALGORITHM_REVISION = "HOUSE_DELAY_GRID_0_5H_V4_PHYSICAL_CONSTRAINED"
BURN_IN = 96  # maximum 24 h; four storage time constants per candidate
MIN_TRAIN = 7 * 96
HORIZONS = (6, 12, 24)
MIN_BLOCKS = 2
ROOM_RMSE_LIMIT = .5
ROOM_MAX_LIMIT = 1.5
MIN_IMPROVEMENT = .10


@dataclass(frozen=True)
class FireplaceSettings:
    """Nominal daily profile, never a measurement of combustion or its energy."""
    enabled: bool = False
    start_local: str = "18:00"
    end_local: str = "22:00"
    tail_hours: int = 2
    timezone: str = "Europe/Warsaw"

    def __post_init__(self):
        if type(self.enabled) is not bool or type(self.tail_hours) is not int or not 1 <= self.tail_hours <= 4:
            raise ValueError("invalid fireplace enabled/tail option")
        def minute(value):
            if not isinstance(value, str) or len(value) != 5 or value[2] != ":" or not (value[:2]+value[3:]).isascii() or not (value[:2]+value[3:]).isdigit():
                raise ValueError("fireplace time must be HH:MM")
            h,m = map(int,value.split(":"))
            if not 4 <= h <= 23 or m not in (0,15,30,45):
                raise ValueError("fireplace times must be quarter-aligned between 04:00 and 23:45")
            return 60*h+m
        if not 60 <= minute(self.end_local)-minute(self.start_local) <= 720:
            raise ValueError("fireplace requires a same-day 1–12 h window")
        ZoneInfo(self.timezone)

    @classmethod
    def load(cls, raw):
        return cls(raw.get("thermal_fireplace_enabled",False),
                   raw.get("thermal_fireplace_start_local","18:00"),
                   raw.get("thermal_fireplace_end_local","22:00"),
                   raw.get("thermal_fireplace_tail_hours",2),raw["timezone"])

    def metadata(self):
        return {"source":"ASSUMED_LOCAL_DAILY_SCHEDULE","measured":False,
                "start_local":self.start_local,"end_local":self.end_local,
                "timezone":self.timezone,"tail_time_constant_h":self.tail_hours,
                "tail_cutoff_h":3*self.tail_hours}

    def profile(self, start):
        """Mean dimensionless profile in a UTC quarter; tail in elapsed, not wall-clock hours."""
        if not self.enabled:
            return 0.
        start=aware(start).astimezone(timezone.utc)
        end=start+SLOT
        tz=ZoneInfo(self.timezone)
        local_day=start.astimezone(tz).date()
        total=0.
        for day in (local_day-timedelta(days=1),local_day,local_day+timedelta(days=1)):
            a=datetime.combine(day,time.fromisoformat(self.start_local),tz).astimezone(timezone.utc)
            b=datetime.combine(day,time.fromisoformat(self.end_local),tz).astimezone(timezone.utc)
            active=max(0.,(min(end,b)-max(start,a)).total_seconds()/3600)
            lo=max(0.,(start-b).total_seconds()/3600)
            hi=min(3*self.tail_hours,(end-b).total_seconds()/3600)
            tail=self.tail_hours*(exp(-lo/self.tail_hours)-exp(-hi/self.tail_hours)) if hi>lo else 0.
            total+=active+tail
        return total/DT


def heat_input(r):
    """Signed room-circuit transfer; never substitute a missing channel with zero.

    Confirmed DHW uses the tank circuit, so CO input is zero, not DHW energy.
    Mixed mode is admitted only with known zero CWU/cooling and signed transfer
    (the existing source guarantees ROOM for that entire quarter).
    """
    if r.mode == "DHW" and r.signed_water_proxy_kw is None:
        return 0.
    if r.mode in {"HEAT", "IDLE", "DEFROST"} or (
            r.mode == "MIXED" and r.dhw == 0 and r.cool == 0):
        return r.signed_water_proxy_kw
    return None

