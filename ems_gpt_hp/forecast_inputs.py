"""One read-only CO input contract for A, B and C; units are source-defined.

No hourly upsampling, interpolation, row mixing, or inferred zero. A live
quarter needs 15 observed minutes; a Recorder value already represents three
native five-minute means (telemetry.prepare). Other HP channels need not be
present for a complete CO-electricity/outdoor pair.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from math import isclose, isfinite
from .history_seed import LIVE_SOURCE, QUARTER_SOURCES
from .hourly import Quarter, SLOT
from .learning_data import aware, quarter_at
from .telemetry import MODES
from .modulation_research import known_frequency

INPUT_CONTRACT = "CO_INPUT_V2"
A_MODEL_KIND = "QUARTER_HOUR_CO_0.5.2"


def number(value, lo, hi):
    if value is None or isinstance(value, (bool, str, bytes)):
        return None
    try:
        v = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return v if isfinite(v) and lo <= v <= hi else None


@dataclass(frozen=True)
class Input:
    quarter: Quarter
    source: str
    available_at: object
    humidity_pct: float | None
    defrost_minutes: int | None
    signed_water_proxy_kw: float | None
    co_quality: str
    compressor_hz: float | None = None
    operating_mode: str | None = None

    @property
    def paired(self):
        return self.quarter.electric_kw is not None and self.quarter.outdoor_c is not None


def normalize(row):
    t = aware(row["slot_start_utc"])
    src = row.get("source")
    live = src == LIVE_SOURCE
    valid = (row.get("sample_count") == 15 and row.get("expected_samples") == 15
             if live else src in QUARTER_SOURCES)
    def power(native, energy, lo, hi):
        if not valid:
            return None, "INCOMPLETE_LIVE" if live else "UNKNOWN_SOURCE"
        raw = row.get(native)
        if not live:
            n = number(raw, lo, hi)
            return n, "VALID" if n is not None else "MISSING" if raw is None else "INVALID"
        kwh = row.get(energy)
        n = number(kwh, lo / 4, hi / 4)
        if n is None:
            return None, "MISSING" if kwh is None else "INVALID"
        kw = n * 4
        if raw is not None:
            native_kw = number(raw, lo, hi)
            if native_kw is None or not isclose(kw, native_kw, rel_tol=1e-6, abs_tol=1e-6):
                return None, "UNIT_CONFLICT"
        return kw, "VALID"

    co, reason = power("electric", "co_electric_kwh", 0, 30)
    def field(name, lo, hi):
        return number(row.get(name), lo, hi) if valid else None
    q = Quarter(t, co, field("outdoor", -50, 55),
                power("heat", "co_thermal_kwh", -20, 30)[0],
                field("inlet", 0, 85), field("outlet", 0, 85),
                power("dhw", "dhw_electric_kwh", 0, 30)[0],
                power("cool", "cool_electric_kwh", 0, 30)[0])
    stamp = row.get("updated_at_utc" if live else "imported_at_utc") if valid else None
    # A reads committed rows now; B/C historic decisions need explicit availability.
    at = max(t + SLOT, aware(stamp)) + timedelta(minutes=1) if stamp is not None else None
    temperature_stamp=row.get("temperature_available_at_utc")
    if at is not None and temperature_stamp is not None:
        at=max(at,aware(temperature_stamp)+timedelta(minutes=1))
    duty = row.get("defrost_sample_minutes") if valid and live else None
    duty = duty if type(duty) is int and 0 <= duty <= 15 else None
    return Input(q, src if valid or live else "UNKNOWN", at, field("rh", 0, 100),
                 duty, field("signed_water_proxy_kw", -30, 30), reason,
                 field("freq",0,150),row.get("mode") if valid and row.get("mode") in MODES else None)


def select_rows(live, seed, recovered):
    """Select a whole row by forecast eligibility, not unrelated sensors.

    A complete CO/weather pair beats a partial row. Ties prefer live, original
    seed, recovered seed in that order. Never synthesize a composite row.
    """
    chosen = {}
    for priority, rows in ((2, live), (1, seed), (0, recovered)):
        for original in rows:
            row = dict(original, source=LIVE_SOURCE) if priority == 2 else dict(original)
            n = normalize(row)
            rank = (int(n.paired), int(n.quarter.electric_kw is not None),
                    int(n.quarter.outdoor_c is not None), priority)
            t = n.quarter.start
            if t not in chosen or rank > chosen[t][0]:
                chosen[t] = (rank, row)
    return [chosen[t][1] for t in sorted(chosen)]


def inputs(rows, origin):
    origin = quarter_at(origin)
    values = {}
    for row in rows:
        n = normalize(row)
        t = n.quarter.start
        if t >= origin:
            continue
        if t in values:
            raise ValueError("duplicate forecast input")
        values[t] = n
    return [values[t] for t in sorted(values)]


def context_gaps(values, origin, decision_at=None):
    """Describe only missing/invalid CO or outdoor values and causal availability."""
    origin = quarter_at(origin)
    decision = aware(decision_at) if decision_at is not None else None
    by_time = {n.quarter.start:n for n in values}
    gaps = []
    for i in range(96,0,-1):
        t = origin-i*SLOT
        n = by_time.get(t)
        reasons = []
        if n is None:
            reasons = ["MISSING_ROW"]
        else:
            if n.quarter.electric_kw is None:
                reasons.append("CO_"+n.co_quality)
            if n.quarter.outdoor_c is None:
                reasons.append("OUTDOOR_MISSING_OR_INVALID")
            if not reasons and decision is not None:
                if n.available_at is None:
                    reasons.append("AVAILABILITY_UNKNOWN")
                elif n.available_at > decision:
                    reasons.append("NOT_AVAILABLE_AT_DECISION")
        if reasons:
            gaps.append({"slot_start_utc":t.isoformat(),"reasons":reasons,
                         "available_at_utc":n.available_at.isoformat() if n is not None and n.available_at is not None else None})
    return gaps


def quality(values, origin, decision_at=None, days=None):
    origin = quarter_at(origin)
    decision_at = aware(decision_at) if decision_at is not None else origin
    by_time = {n.quarter.start:n for n in values}
    context = [by_time.get(origin-i*SLOT) for i in range(1,97)]
    paired = [n for n in values if n.paired]
    causal = [n for n in paired if n.available_at is not None and n.available_at <= decision_at]
    known_duty = [n for n in causal if n.humidity_pct is not None and n.defrost_minutes is not None]
    known_hz = [n for n in causal if known_frequency(n.operating_mode,n.compressor_hz) is not None]
    recent = [n for n in causal if origin-24*SLOT<=n.quarter.start<origin]
    span = int((origin-values[0].quarter.start)/SLOT) if values else 0
    expected = days*96 if days is not None else span
    return {"contract":INPUT_CONTRACT, "expected_slots":expected, "observed_slots":len(values),
            "missing_rows":max(0,expected-len(values)), "history_span_slots":span,
            "co_slots":sum(n.quarter.electric_kw is not None for n in values),
            "outdoor_slots":sum(n.quarter.outdoor_c is not None for n in values),
            "paired_slots":len(paired), "zero_co_slots":sum(n.quarter.electric_kw==0 for n in values),
            "co_quality":dict(Counter(n.co_quality for n in values)),
            "paired_by_source":dict(Counter(n.source for n in paired)),
            "a":{"minimum_paired_slots":14*96,
                 "context_paired_slots":sum(n is not None and n.paired for n in context),
                 "context_gaps":context_gaps(values,origin)},
            "b":{"causal_paired_slots":len(causal),
                 "causal_co_label_slots":sum(n.quarter.electric_kw is not None and n.available_at is not None
                                             and n.available_at<=decision_at for n in values),
                 "context_paired_slots":sum(n is not None and n.paired and n.available_at is not None
                                            and n.available_at<=decision_at for n in context),
                 "unknown_availability_slots":sum(n.available_at is None for n in paired),
                 "context_gaps":context_gaps(values,origin,decision_at)},
            "c":{"known_humidity_slots":sum(n.humidity_pct is not None for n in causal),
                 "known_humidity_and_duty_slots":len(known_duty),
                 "known_zero_duty_slots":sum(n.defrost_minutes==0 for n in known_duty)},
            "c_plus":{"known_co_frequency_slots":len(known_hz),
                      "known_idle_frequency_slots":sum(n.operating_mode=="IDLE" for n in known_hz),
                      "recent_co_frequency_slots":sum(known_frequency(n.operating_mode,n.compressor_hz) is not None for n in recent),
                      "recent_defrost_slots":sum(n.defrost_minutes is not None for n in recent),
                      "defrost_event_quarters":sum(n.defrost_minutes>0 for n in known_duty)}}

