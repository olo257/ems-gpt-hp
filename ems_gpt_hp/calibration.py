"""Chronological calibration; no estimates from missing or fabricated data."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from math import exp, isfinite, sqrt
from statistics import median
import numpy as np
from .data import Observation, SLOT, complete_pair, validate_sequence, utc_slot
from .physics import ThermalParameters, ThermalState, advance, smooth, bounded

MIN_TRAIN_SLOTS = 7 * 96
MIN_VALIDATION_SLOTS = 96
MIN_SEGMENT_SLOTS = 24
MAX_SEGMENT_SLOTS = 96
BURN_IN = 96


class CalibrationError(ValueError):
    """No accepted calibration; caller must preserve previous verified model."""


def _solve(x, y, label):
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if x.ndim != 2 or len(x) < x.shape[1] * 10 or not np.isfinite(x).all() or not np.isfinite(y).all():
        raise CalibrationError(f"{label}: insufficient valid observations")
    scale = np.linalg.norm(x, axis=0)
    if (scale <= 1e-10).any():
        raise CalibrationError(f"{label}: missing excitation")
    normalized = x / scale
    result, _, rank, singular = np.linalg.lstsq(normalized, y, rcond=None)
    if rank != x.shape[1] or singular[-1] <= 0 or singular[0] / singular[-1] > 1e5:
        raise CalibrationError(f"{label}: poorly identifiable parameters")
    return [float(v) for v in result / scale]


@dataclass(frozen=True)
class CopModel:
    coefficients: tuple[float, float, float, float]
    minimums: tuple[float, float, float]
    maximums: tuple[float, float, float]
    idle_kw: float | None = None

    def __post_init__(self):
        if len(self.coefficients) != 4 or len(self.minimums) != 3 or len(self.maximums) != 3:
            raise ValueError("invalid COP shape")
        if not all(isfinite(x) for x in (*self.coefficients, *self.minimums, *self.maximums)):
            raise ValueError("invalid COP values")
        if any(lo >= hi for lo, hi in zip(self.minimums, self.maximums)):
            raise ValueError("invalid COP domain")
        if self.idle_kw is not None:
            bounded("idle_kw", self.idle_kw, 0, 2)

    def predict(self, outdoor_c, water_c, heat_kw):
        vals = (outdoor_c, water_c, heat_kw)
        if not all(isfinite(x) and lo - 1e-8 <= x <= hi + 1e-8
                   for x, lo, hi in zip(vals, self.minimums, self.maximums)):
            return None
        log_cop = self.coefficients[0] + sum(c * x for c, x in zip(self.coefficients[1:], vals))
        if not 0 <= log_cop <= np.log(8):
            return None
        return float(exp(log_cop))


@dataclass(frozen=True)
class Calibration:
    thermal: ThermalParameters
    cop: CopModel | None
    idle_kw: float | None
    data_origin: str
    trained_until_utc: str
    calibrated_through_utc: str
    validation: dict
    schema_version: int = 1

    def __post_init__(self):
        if self.schema_version != 1 or self.data_origin not in ("USER_CSV_UNVERIFIED", "SYNTHETIC"):
            raise ValueError("invalid calibration provenance")
        if utc_slot(self.trained_until_utc) >= utc_slot(self.calibrated_through_utc):
            raise ValueError("calibration must include a later chronological holdout")
        if self.idle_kw is not None:
            bounded("idle_kw", self.idle_kw, 0, 2)
        if self.validation.get("accepted") is not True:
            raise ValueError("calibration was not accepted")

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, raw):
        if raw.get("schema_version") != 1 or raw.get("validation", {}).get("accepted") is not True:
            raise ValueError("model unaccepted or unsupported")
        return cls(thermal=ThermalParameters(**raw["thermal"]),
                   cop=CopModel(**raw["cop"]) if raw.get("cop") else None,
                   idle_kw=raw.get("idle_kw"), data_origin=raw["data_origin"],
                   trained_until_utc=raw["trained_until_utc"],
                   calibrated_through_utc=raw["calibrated_through_utc"], validation=raw["validation"])


def _track(rows, p):
    """Track slow state strictly from available past observations, reset at gaps."""
    state = None
    age = 0
    tracking = {}
    prev = None
    for row in rows:
        if row.room_c is None or row.irradiance_wm2 is None:
            prev, state, age = None, None, 0
            continue
        if prev is None or row.start - prev.start != SLOT:
            state = (row.room_c, row.irradiance_wm2)
            age = 0
        else:
            mass, sun = state
            state = (smooth(mass, (prev.room_c + row.room_c) / 2, .25, p.mass_tau_h),
                     smooth(sun, prev.irradiance_wm2, .25, p.solar_tau_h))
            age += 1
        tracking[row.start] = (*state, age)
        prev = row
    return tracking


def _valid_pairs(rows, tracking):
    return [(a, b) for a, b in zip(rows, rows[1:])
            if complete_pair(a, b) and tracking.get(a.start, (None, None, -1))[2] >= BURN_IN]


def _fit_water(pairs, n):
    x, y = [], []
    for a, b in pairs:
        avg_excess = max(0, (a.water_c + b.water_c - a.room_c - b.room_c) / 2)
        x.append(((b.water_c - a.water_c) / .25, avg_excess ** n))
        y.append(a.heat_into_water_kw)
    return _solve(x, y, "water")


def _fit_house(pairs, track, emitter, n, base):
    x, y = [], []
    for a, b in pairs:
        room = (a.room_c + b.room_c) / 2
        mass, sun, _ = track[a.start]
        mass = smooth(mass, room, .125, base.mass_tau_h)
        sun = smooth(sun, a.irradiance_wm2, .125, base.solar_tau_h)
        heat = emitter * max(0, (a.water_c + b.water_c) / 2 - room) ** n
        delta = a.outdoor_c - room
        x.append((delta, delta * a.wind_kmh, mass-room, 1, a.irradiance_wm2/1000, sun/1000, heat))
        y.append((b.room_c-a.room_c) / .25)
    loss, wind, mass, gain, solar, slow, inv_c = _solve(x, y, "house")
    if inv_c <= 0:
        raise CalibrationError("house: nonpositive room capacity")
    c = 1 / inv_c
    return dict(loss_kw_k=loss*c, wind_loss_kw_k_per_kmh=wind*c,
                room_capacity_kwh_k=c, mass_coupling_kw_k=mass*c,
                internal_gain_kw=gain*c, solar_gain_kw_per_kwm2=solar*c,
                slow_solar_gain_kw_per_kwm2=slow*c)


def _validate(p, valid_pairs, track):
    """Independent 6–24h forward simulations, no re-initialisation within block."""
    segments, block = [], []
    for pair in valid_pairs:
        if block and (block[-1][1].start != pair[0].start or len(block) == MAX_SEGMENT_SLOTS):
            if len(block) >= MIN_SEGMENT_SLOTS:
                segments.append(block)
            block = []
        block.append(pair)
    if len(block) >= MIN_SEGMENT_SLOTS:
        segments.append(block)
    n = sum(len(b) for b in segments)
    if n < MIN_VALIDATION_SLOTS:
        raise CalibrationError("holdout: insufficient contiguous 6–24h blocks")
    room_err, water_err, last_err = [], [], []
    for block in segments:
        a = block[0][0]
        mass, sun, _ = track[a.start]
        state = ThermalState(a.room_c, a.water_c, mass, sun)
        for a, b in block:
            state = advance(p, state, a.weather, a.heat_into_water_kw).state
            room_err.append(state.room_c - b.room_c)
            water_err.append(state.water_c - b.water_c)
        last_err.append(abs(room_err[-1]))
    rmse = lambda v: sqrt(sum(e*e for e in v) / len(v))
    result = {"room_rmse_c": rmse(room_err), "water_rmse_c": rmse(water_err),
              "room_max_abs_c": max(map(abs, room_err)), "terminal_room_mae_c": sum(last_err)/len(last_err),
              "validation_slots": n, "validation_blocks": len(segments),
              "longest_validation_h": max(map(len, segments))*.25}
    if result["room_rmse_c"] > .5 or result["water_rmse_c"] > 2.0 or result["room_max_abs_c"] > 1.5:
        raise CalibrationError(f"holdout failed quality gate: {result}")
    return result


def _cop_points(rows):
    points = []
    for prev, r in zip(rows, rows[1:]):
        if (r.mode != "HEAT" or prev.mode != "HEAT" or r.start-prev.start != SLOT
            or None in (r.outdoor_c, r.water_c, r.heat_into_water_kw, r.electric_kw)
            or r.electric_kw < .05 or r.heat_into_water_kw < .3):
            continue
        cop = r.heat_into_water_kw/r.electric_kw
        if 1 <= cop <= 8:
            points.append(((r.outdoor_c, r.water_c, r.heat_into_water_kw), cop, r.electric_kw))
    return points


def _fit_cop(train, valid):
    idle = [r.electric_kw for r in train if r.mode == "IDLE" and r.electric_kw is not None]
    idle_kw = float(median(idle)) if len(idle) >= 16 and max(idle) <= 2 else None
    pts, test = _cop_points(train), _cop_points(valid)
    try:
        if len(pts) < 96 or len(test) < 24:
            raise CalibrationError("COP: insufficient stable heating observations")
        co = _solve([(1, *v) for v, _, _ in pts], [np.log(c) for _, c, _ in pts], "COP")
        cols = list(zip(*(v for v, _, _ in pts)))
        model = CopModel(tuple(co), tuple(map(min, cols)), tuple(map(max, cols)), idle_kw)
        errs = []
        for v, _, measured in test:
            cop = model.predict(*v)
            if cop is not None:
                errs.append(abs(v[-1]/cop-measured))
        if len(errs) < 24 or len(errs)/len(test) < .6:
            raise CalibrationError("COP: inadequate holdout domain coverage")
        mae = sum(errs)/len(errs)
        if mae > .5:
            raise CalibrationError("COP: holdout electrical MAE exceeds 0.5 kW")
        return model, idle_kw, {"cop_status": "EMPIRICAL_ACCEPTED", "electric_mae_kw": mae,
                               "cop_validation_slots": len(errs), "cop_validation_coverage": len(errs)/len(test)}
    except (CalibrationError, ValueError) as err:
        return None, idle_kw, {"cop_status": "UNAVAILABLE", "cop_reason": str(err)}


def fit(rows: list[Observation], *, data_origin="USER_CSV_UNVERIFIED",
        defaults: ThermalParameters | None = None) -> Calibration:
    validate_sequence(rows)
    if data_origin not in ("USER_CSV_UNVERIFIED", "SYNTHETIC"):
        raise ValueError("unknown data origin")
    base = defaults or ThermalParameters()
    cut = int(len(rows) * .8)
    if cut < MIN_TRAIN_SLOTS or len(rows)-cut < MIN_VALIDATION_SLOTS:
        raise CalibrationError("need at least seven training days plus independent holdout; 40 heating days recommended")
    track = _track(rows, base)
    train_pairs = _valid_pairs(rows[:cut], track)
    valid_pairs = _valid_pairs(rows[cut:], track)
    if len(train_pairs) < MIN_TRAIN_SLOTS:
        raise CalibrationError("insufficient complete training quarters after 24h burn-in")
    try:
        water, emitter = _fit_water(train_pairs, base.emitter_exponent)
        changes = _fit_house(train_pairs, track, emitter, base.emitter_exponent, base)
        p = ThermalParameters(**{**asdict(base), **changes, "water_capacity_kwh_k": water, "emitter_kw_k_n": emitter})
        metrics = _validate(p, valid_pairs, track)
    except (ValueError, OverflowError) as err:
        raise CalibrationError(str(err)) from err
    cop, idle, cop_metrics = _fit_cop(rows[:cut], rows[cut:])
    return Calibration(p, cop, idle, data_origin, rows[cut-1].start.isoformat(),
                       rows[-1].start.isoformat(),
                       {"accepted": True, "training_slots": len(train_pairs), **metrics, **cop_metrics})
