"""C+ shadow: expected compressor modulation and defrost occurrence.

All features are observations available at the historic issuance or the
archived weather forecast. The predicted quantity is inclusive CO kWh,
not compressor control, gross thermal defrost loss, or a future measurement.
"""
from collections import defaultdict
from dataclasses import dataclass
from math import exp, floor, isfinite
from statistics import mean
from .hourly import SLOT, HORIZON_SLOTS, _ridge

MODEL_KIND = "CO_C_PLUS_0.5.3"
MIN_BIN_SLOTS = 24
MIN_BIN_DAYS = 2
RECENT_SLOTS = 24
MIN_RECENT = 16
MIN_ISSUE_DAYS = 7
MIN_UNIQUE_TARGETS = 288
MIN_TRAIN_EXAMPLES = 576
# Explicit research assumption, no control or claim of identified time constant.
CONTEXT_HALF_LIFE_HOURS = 6.0


def known_frequency(mode, frequency_hz):
    """Only proven space-heating or idle measurements, not DHW/defrost/mixed.

    HEAT classification from telemetry requires >=10 Hz throughout the
    quarter. IDLE is confirmed at 0 Hz; missing/unknown never means off.
    """
    if frequency_hz is None or isinstance(frequency_hz,(bool,str,bytes)):
        return None
    if not isfinite(frequency_hz):return None
    if mode == "HEAT" and 10 <= frequency_hz <= 150:
        return float(frequency_hz)
    if mode == "IDLE" and frequency_hz == 0:
        return 0.
    return None


def temperature_bin(t):
    return floor(t / 3)


def frost_bin(t, rh):
    return temperature_bin(t), floor(rh / 10)


def _supported(rows):
    return len(rows) >= MIN_BIN_SLOTS and len({t.date() for t, _ in rows}) >= MIN_BIN_DAYS


@dataclass(frozen=True)
class FrostBin:
    slots: int
    probability: float
    fraction: float


@dataclass(frozen=True)
class FrequencyBin:
    slots: int
    mean_hz: float
    idle_share: float


@dataclass(frozen=True)
class Profile:
    frost: dict
    frequency: dict
    recent_hz: float | None
    recent_defrost_fraction: float | None
    recent_frequency_slots: int
    recent_defrost_slots: int

    @property
    def context_ready(self):
        return self.recent_hz is not None and self.recent_defrost_fraction is not None

    def diagnostics(self):
        return dict(recent_frequency_slots=self.recent_frequency_slots,
                    recent_defrost_slots=self.recent_defrost_slots,
                    minimum_recent_slots=MIN_RECENT,
                    supported_frequency_bins=len(self.frequency),
                    supported_defrost_bins=len(self.frost),
                    minimum_bin_slots=MIN_BIN_SLOTS,minimum_bin_days=MIN_BIN_DAYS)


def profile(history, origin, cutoff):
    """No post-origin readings or late imports at a historical decision."""
    frost,frequency=defaultdict(list),defaultdict(list)
    recent_hz,recent_defrost=[],[]
    for t,r in history.items():
        if t>=origin or r.available_at>cutoff:
            continue
        q=r.quarter
        recent=origin-RECENT_SLOTS*SLOT<=t
        d=r.defrost_minutes
        if d is not None:
            if recent:recent_defrost.append(d/15.)
            if q.outdoor_c is not None and r.humidity_pct is not None:
                frost[frost_bin(q.outdoor_c,r.humidity_pct)].append((t,d/15.))
        hz=known_frequency(r.operating_mode,r.compressor_hz)
        if hz is not None:
            if recent:recent_hz.append(hz)
            if q.outdoor_c is not None:
                frequency[temperature_bin(q.outdoor_c)].append((t,hz))
    fb={k:FrostBin(len(v),mean(x>0 for _,x in v),mean(x for _,x in v))
        for k,v in frost.items() if _supported(v)}
    mb={k:FrequencyBin(len(v),mean(x for _,x in v),mean(x==0 for _,x in v))
        for k,v in frequency.items() if _supported(v)}
    return Profile(fb,mb,mean(recent_hz) if len(recent_hz)>=MIN_RECENT else None,
                   mean(recent_defrost) if len(recent_defrost)>=MIN_RECENT else None,
                   len(recent_hz),len(recent_defrost))


def feature(p,weather,lead_slots,risk):
    """Forecast-bin priors plus decaying recent state; no realized future Hz.

    C retains its original defrost duty feature. C+ adds occurrence probability,
    temperature-conditioned mean frequency/idle share and short-lived recent
    state. These are empirical covariates, not predictions of individual starts.
    """
    if not p.context_ready or risk is None:
        return None
    d=p.frost.get(frost_bin(weather.temperature_c,weather.humidity_pct))
    m=p.frequency.get(temperature_bin(weather.temperature_c))
    if d is None or m is None:
        return None
    decay=exp(-0.6931471805599453*lead_slots*.25/CONTEXT_HALF_LIFE_HOURS)
    return (d.probability,m.mean_hz,m.idle_share,
            (p.recent_hz-m.mean_hz)*decay,p.recent_defrost_fraction*decay)


EMPTY_STEP=dict(c_plus_kwh=None,c_plus_c_matched_kwh=None,
                c_plus_expected_defrost_probability=None,c_plus_expected_defrost_minutes=None,
                c_plus_conditional_defrost_minutes=None,
                c_plus_expected_frequency_hz=None,c_plus_expected_idle_share=None,
                c_plus_defrost_support=None,c_plus_frequency_support=None)


class Study:
    """Match C and C+ on exactly identical training labels and issue dates."""
    def __init__(self):
        self.x=[];self.xc=[];self.y=[];self.days=set();self.targets=set()
        self.vintages=[]
        self.current=None;self.c=None;self.plus=None

    def add(self,p,w,lead,risk,base,target,issue,weather_digest):
        f=feature(p,w,lead,risk)
        if f is None:return
        # Both x and xc train on precisely this same measured CO electricity.
        base=(*base,risk)
        self.x.append(base);self.xc.append((*base,*f));self.y.append(target)
        self.days.add(issue.date());self.targets.add(w.start)
        if not self.vintages or self.vintages[-1]!=weather_digest:
            self.vintages.append(weather_digest)

    def prepare(self,p):
        self.current=p
        if not p.context_ready:return "INSUFFICIENT_RECENT_MODULATION_OR_DEFROST"
        if len(self.days)<MIN_ISSUE_DAYS:return "INSUFFICIENT_MATCHED_ISSUE_DAYS"
        if len(self.targets)<MIN_UNIQUE_TARGETS or len(self.y)<MIN_TRAIN_EXAMPLES:
            return "INSUFFICIENT_MATCHED_TRAINING"
        self.c=_ridge(self.x,self.y);self.plus=_ridge(self.xc,self.y)
        if self.c is None or self.plus is None:return "INSUFFICIENT_MATCHED_FIT"
        return None

    def step(self,w,lead,risk,base,predict):
        out=dict(EMPTY_STEP)
        f=feature(self.current,w,lead,risk) if self.current else None
        if f is None:return out
        d=self.current.frost[frost_bin(w.temperature_c,w.humidity_pct)]
        m=self.current.frequency[temperature_bin(w.temperature_c)]
        out.update(c_plus_expected_defrost_probability=d.probability,
                   c_plus_expected_defrost_minutes=d.fraction*15,
                   c_plus_conditional_defrost_minutes=min(15.,d.fraction*15/d.probability) if d.probability else None,
                   c_plus_expected_frequency_hz=m.mean_hz,c_plus_expected_idle_share=m.idle_share,
                   c_plus_defrost_support=d.slots,c_plus_frequency_support=m.slots)
        if self.c is not None and self.plus is not None:
            base=(*base,risk)
            out.update(c_plus_c_matched_kwh=predict(self.c,base),
                       c_plus_kwh=predict(self.plus,(*base,*f)))
        return out

    def metadata(self,reason,steps):
        n=sum(s.get("c_plus_kwh") is not None for s in steps)
        if reason is None:
            reason=None if n==HORIZON_SLOTS else "PARTIAL_SUPPORTED_WEATHER" if n else "NO_SUPPORTED_WEATHER_BINS"
        return {"c_plus_model_kind":MODEL_KIND,
                "c_plus_status":"RESEARCH_COMPLETE" if n==HORIZON_SLOTS else "RESEARCH_PARTIAL" if n else "UNAVAILABLE",
                "c_plus_reason":reason,
                "c_plus_training_examples":len(self.y),
                "c_plus_unique_training_targets":len(self.targets),
                "c_plus_training_issue_days":len(self.days),
                "c_plus_training_vintages":self.vintages,
                "c_plus_available_slots":n,
                "c_plus_diagnostics":self.current.diagnostics() if self.current else {}}
