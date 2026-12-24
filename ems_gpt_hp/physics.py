"""Lumped thermal model (kW, kWh, hours, °C).

Thermal-mass/sun exponential smoothing and emitter relations are adapted from
HeishaOpt house_model.py, MIT, copyright (c) 2026 Heronimonimo. See NOTICE.
The energy-conserving numerical integrator and validation are independent.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
import math


def bounded(name: str, value: float, lower: float, upper: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}: must be a number")
    if not math.isfinite(value) or not lower <= value <= upper:
        raise ValueError(f"{name}: must be finite in [{lower}, {upper}]")


@dataclass(frozen=True)
class ThermalParameters:
    loss_kw_k: float = 0.14
    wind_loss_kw_k_per_kmh: float = 0.001
    room_capacity_kwh_k: float = 9.0
    mass_coupling_kw_k: float = 0.55
    internal_gain_kw: float = 0.25
    solar_gain_kw_per_kwm2: float = 1.0
    slow_solar_gain_kw_per_kwm2: float = 0.7
    water_capacity_kwh_k: float = 0.45
    emitter_kw_k_n: float = 0.27
    emitter_exponent: float = 1.1
    mass_tau_h: float = 12.0
    solar_tau_h: float = 3.0

    def __post_init__(self):
        bounds = {
            "loss_kw_k": (.005, 3), "wind_loss_kw_k_per_kmh": (0, .1),
            "room_capacity_kwh_k": (.5, 200), "mass_coupling_kw_k": (0, 20),
            "internal_gain_kw": (-3, 10), "solar_gain_kw_per_kwm2": (0, 20),
            "slow_solar_gain_kw_per_kwm2": (0, 20), "water_capacity_kwh_k": (.08, 20),
            "emitter_kw_k_n": (.01, 2), "emitter_exponent": (1.0, 1.6),
            "mass_tau_h": (1, 48), "solar_tau_h": (.5, 24),
        }
        for f in fields(self):
            bounded(f.name, getattr(self, f.name), *bounds[f.name])


@dataclass(frozen=True)
class ThermalState:
    room_c: float
    water_c: float
    mass_c: float
    slow_irradiance_wm2: float = 0.0

    def __post_init__(self):
        bounded("room_c", self.room_c, -5, 55)
        bounded("water_c", self.water_c, 0, 85)
        bounded("mass_c", self.mass_c, -5, 55)
        bounded("slow_irradiance_wm2", self.slow_irradiance_wm2, 0, 1600)


@dataclass(frozen=True)
class Weather:
    outdoor_c: float
    wind_kmh: float
    irradiance_wm2: float

    def __post_init__(self):
        bounded("outdoor_c", self.outdoor_c, -50, 55)
        bounded("wind_kmh", self.wind_kmh, 0, 150)
        bounded("irradiance_wm2", self.irradiance_wm2, 0, 1600)


@dataclass(frozen=True)
class StepResult:
    state: ThermalState
    heat_to_room_kwh: float
    heat_into_water_kwh: float
    water_storage_delta_kwh: float


def smooth(previous: float, current: float, dt_h: float, tau_h: float) -> float:
    return previous + (1.0 - math.exp(-dt_h / tau_h)) * (current - previous)


def emitted_heat(p: ThermalParameters, water_c: float, room_c: float) -> float:
    return p.emitter_kw_k_n * max(0.0, water_c - room_c) ** p.emitter_exponent


def advance(p: ThermalParameters, start: ThermalState, weather: Weather,
            heat_into_water_kw: float, dt_h: float = .25) -> StepResult:
    """Predict under an externally supplied thermal input, never a command.

    Absolute water node conserves energy. A signed input can represent an
    explicitly provided defrost draw. It is not inferred automatically.
    """
    bounded("heat_into_water_kw", heat_into_water_kw, -20, 30)
    bounded("dt_h", dt_h, 1 / 3600, 1)
    room, water, mass, sun = (start.room_c, start.water_c, start.mass_c,
                             start.slow_irradiance_wm2)
    substeps = max(1, math.ceil(dt_h * 120))  # max 30 seconds
    h = dt_h / substeps
    delivered = 0.0
    for _ in range(substeps):
        emission = emitted_heat(p, water, room)
        sun_next = smooth(sun, weather.irradiance_wm2, h, p.solar_tau_h)
        loss = (p.loss_kw_k + p.wind_loss_kw_k_per_kmh * weather.wind_kmh) * (weather.outdoor_c - room)
        gains = (p.internal_gain_kw
                 + p.solar_gain_kw_per_kwm2 * weather.irradiance_wm2 / 1000
                 + p.slow_solar_gain_kw_per_kwm2 * (sun + sun_next) / 2000)
        room_next = room + h * (loss + gains + emission + p.mass_coupling_kw_k * (mass - room)) / p.room_capacity_kwh_k
        water += h * (heat_into_water_kw - emission) / p.water_capacity_kwh_k
        mass = smooth(mass, (room + room_next) / 2, h, p.mass_tau_h)
        delivered += h * emission
        room, sun = room_next, sun_next
    result = ThermalState(room, water, mass, sun)
    return StepResult(result, delivered, heat_into_water_kw * dt_h,
                      p.water_capacity_kwh_k * (water - start.water_c))
