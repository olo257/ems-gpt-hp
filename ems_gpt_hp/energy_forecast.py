"""Causal historical baselines for three independent HP energy channels."""
from collections import defaultdict
from datetime import timedelta
from statistics import mean

from .forecast_inputs import number
from .hourly import HORIZON_SLOTS, SLOT
from .learning_data import aware

CONTRACT = "HP_ENERGY_PROFILE_V1"
LOOKBACK = timedelta(days=28)
MINIMUM_DAYS = 3
CHANNELS = {
    "co_thermal_kwh": (-5, 7.5),
    "dhw_electric_kwh": (0, 7.5),
    "dhw_thermal_kwh": (0, 7.5),
}


def profile(co, operation, origin, decision, zone):
    """Keep local weekdays/weekends distinct for hot water and preserve real zeros."""
    origin, decision = aware(origin), aware(decision)
    channels = {}
    for channel, limits in CHANNELS.items():
        hot_water = channel.startswith("dhw_")
        measured = operation if hot_water else co

        def period(local):
            return (local.weekday() >= 5 if hot_water else None, local.hour, local.minute)

        history = defaultdict(lambda: defaultdict(list))
        for stamp, record in measured.items():
            value = number(record.get(channel), *limits)
            recorded = record.get(channel + "_recorded_at")
            if (value is None or recorded is None or not origin-LOOKBACK <= stamp < origin
                    or max(aware(recorded), stamp+SLOT) >= decision):
                continue
            local = stamp.astimezone(zone)
            history[period(local)][local.date()].append(value)

        # A repeated autumn quarter contributes once per local day.
        fitted = {key: mean(mean(values) for values in days.values())
                  for key, days in history.items() if len(days) >= MINIMUM_DAYS}
        channels[channel] = [fitted.get(period((origin+i*SLOT).astimezone(zone)))
                             for i in range(HORIZON_SLOTS)]
    return {"contract": CONTRACT, "origin_utc": origin.isoformat(), "channels": channels}
