"""Research-only model-specific conditional electrical prediction.

The catalogue anchors are nominal and not part-load maps or hard limits.
For W25..W35 an explicitly assumed low-lift physics prior is used only
inside the independently validated observation domain. No future inputs,
no optimizer, no inferred defrost load and no control integration.
"""
from __future__ import annotations
from dataclasses import dataclass, asdict
from math import log,exp,isfinite,sqrt,fsum
from statistics import mean
import csv
import numpy as np
from .catalog import CATALOGS
from .data import utc_slot, scalar, SLOT
from .physics import bounded
from .telemetry import quality

MIN_TRAIN=96
MIN_TEST=24
MIN_COVERAGE=.60
MAX_MAE_KW=.5

def _features(ambient,supply,heat):
    return ambient,supply,heat

@dataclass(frozen=True)
class Hybrid:
    model: str
    minimums: tuple
    maximums: tuple
    center: tuple
    scale: tuple
    coefficients: tuple
    intercept: float
    trained_until_utc: str
    validated_through_utc: str
    validation: dict
    schema_version: int=1

    def __post_init__(self):
        if self.model not in CATALOGS or self.schema_version!=1:
            raise ValueError("unsupported model")
        vals=(self.minimums,self.maximums,self.center,self.scale,self.coefficients)
        if any(len(x)!=3 for x in vals) or not all(isfinite(x) for v in vals for x in v) or not isfinite(self.intercept):
            raise ValueError("invalid calibration shape")
        if any(lo>=hi for lo,hi in zip(self.minimums,self.maximums)) or any(s<=0 for s in self.scale):
            raise ValueError("invalid domain")
        if utc_slot(self.trained_until_utc)>=utc_slot(self.validated_through_utc):
            raise ValueError("invalid chronological validation")
        if (self.validation.get("status")!="RESEARCH_ACCEPTED"
            or self.validation.get("coverage",0)<MIN_COVERAGE
            or self.validation.get("train_points",0)<MIN_TRAIN
            or self.validation.get("common_test_points",0)<MIN_TEST
            or self.validation.get("hybrid",{}).get("mae_kw",float("inf"))>MAX_MAE_KW):
            raise ValueError("hybrid validation gate not passed")

    @classmethod
    def from_dict(cls,raw):
        return cls(**raw)

    def predict(self,ambient,supply,heat):
        bounded("ambient",ambient,-50,60);bounded("supply",supply,0,90);bounded("heat",heat,0,30)
        v=_features(ambient,supply,heat)
        if heat<=0 or any(not lo<=x<=hi for x,lo,hi in zip(v,self.minimums,self.maximums)):
            return None
        ref=CATALOGS[self.model].reference(ambient,supply)
        if ref is None:
            return None
        residual=self.intercept+sum(c*(x-m)/s for x,m,s,c in zip(v,self.center,self.scale,self.coefficients))
        # Cap validity by rejecting, not clipping, implausible predictions.
        log_cop=log(ref[0])+residual
        if not 0<=log_cop<=log(8):
            return None
        cop=exp(log_cop)
        return {"cop":cop,"electric_kw":heat/cop,"reference_cop":ref[0],
                "reference_kind":ref[2],"nominal_heat_kw":ref[1],
                "nominal_exceeded":heat>ref[1] if ref[1] is not None else None,
                "research_only":True,"actuation":False}

def _point(row):
    if (row.mode!="HEAT" or None in (row.outdoor,row.outlet,row.heat,row.electric,row.freq)
        or row.heat<.3 or row.electric<.05 or row.freq<10):
        return None
    measured=row.heat/row.electric
    if not 1<=measured<=8:
        return None
    return _features(row.outdoor,row.outlet,row.heat),measured,row.electric

def _metrics(pairs):
    if not pairs:
        return None
    e=[p-y for p,y in pairs]
    truth=sum(y for _,y in pairs)*.25
    return {"n":len(e),"mae_kw":mean(map(abs,e)),"rmse_kw":sqrt(mean(x*x for x in e)),
            "bias_kw":mean(e),"actual_kwh":truth,"predicted_kwh":sum(p for p,_ in pairs)*.25,
            "wape_pct":100*sum(map(abs,e))/sum(y for _,y in pairs) if truth>0 else None}

def _ridge(x,y,penalty=3.0):
    x=np.asarray(x,float);y=np.asarray(y,float)
    center=x.mean(0);scale=x.std(0)
    if np.any(scale<1e-8):
        raise ValueError("insufficient feature excitation")
    z=(x-center)/scale
    beta=np.linalg.solve(z.T@z+penalty*np.eye(z.shape[1]),z.T@(y-y.mean()))
    return center,scale,beta,float(y.mean())

def modulation_diagnostic(rows):
    """Descriptive frequency bins, with a restricted comparison temperature.
    Compressor Hz is measured, not inferred or assumed as a future command.
    """
    eligible=[r for r in rows if _point(r) is not None
              and 2<=r.outdoor<=5 and 29<=r.outlet<=33]
    bins=[]
    for lo,hi in ((10,25),(25,35),(35,50),(50,151)):
        part=[r for r in eligible if lo<=r.freq<hi]
        if part:
            bins.append({"freq_min_hz":lo,"freq_max_exclusive_hz":hi,"n":len(part),
                         "mean_thermal_kw":mean(r.heat for r in part),
                         "mean_electric_kw":mean(r.electric for r in part),
                         "energy_weighted_cop":sum(r.heat for r in part)/sum(r.electric for r in part)})
    return {"scope":"STABLE_CO_A2_TO_A5_W29_TO_W33","n":len(eligible),
            "bins":bins,"causal_effect_not_established":True,
            "future_frequency_not_assumed":True}

def calibrate(rows, model="KIT-WC07K3E5"):
    if model not in CATALOGS:
        raise ValueError("unsupported model")
    if len(rows)<2 or any(b.start-a.start!=SLOT for a,b in zip(rows,rows[1:])):
        raise ValueError("complete time axis required")
    cat=CATALOGS[model]
    cut=int(.8*len(rows))
    train_all=[p for r in rows[:cut] if (p:=_point(r)) is not None]
    test_all=[p for r in rows[cut:] if (p:=_point(r)) is not None]
    def references(points):
        return [(v,c,e,ref) for v,c,e in points if (ref:=cat.reference(v[0],v[1])) is not None]
    train=references(train_all);test=references(test_all)
    report={"schema_version":1,"model":model,"research_only":True,"actuation":False,
            "data_origin":"USER_RECORDER_QUARTER_UNVERIFIED","forecast_kind":"CONDITIONAL_MEASURED_INPUTS",
            "source_start_utc":rows[0].start.isoformat(),"source_end_exclusive_utc":(rows[-1].start+SLOT).isoformat(),
            "train_quarters":cut,"holdout_quarters":len(rows)-cut,
            "stable_train_points":len(train_all),"train_points":len(train),
            "stable_test_points":len(test_all),"test_reference_points":len(test),
            "train_oem_points":sum(x[3][2]=="OEM_NOMINAL_INTERPOLATION" for x in train),
            "test_oem_points":sum(x[3][2]=="OEM_NOMINAL_INTERPOLATION" for x in test),
            "quality":quality(rows),"modulation_diagnostic":modulation_diagnostic(rows),
            "status":"UNAVAILABLE","model_parameters":None,
            "physical_calibration":"NOT_ACCEPTED_SEVEN_DAYS_AND_NO_IRRADIANCE"}
    if len(train)<MIN_TRAIN or len(test)<MIN_TEST:
        return {**report,"reason":"INSUFFICIENT_REFERENCE_POINTS"}
    x=np.asarray([v for v,_,_,_ in train])
    y=[log(c/ref[0]) for _,c,_,ref in train]
    try:
        center,scale,beta,intercept=_ridge(x,y)
        # Fair comparator: purely empirical log COP fit trained on same points.
        ec,es,eb,ei=_ridge(x,[log(c) for _,c,_,_ in train])
    except (ValueError,np.linalg.LinAlgError):
        return {**report,"reason":"INSUFFICIENT_EXCITATION"}
    low,high=x.min(0),x.max(0)
    hybrid,reference,empirical=[],[],[]
    for v,_,e,ref in test:
        if np.any(np.asarray(v)<low) or np.any(np.asarray(v)>high):
            continue
        r=log(ref[0])+intercept+float(((np.asarray(v)-center)/scale)@beta)
        p=ei+float(((np.asarray(v)-ec)/es)@eb)
        if not (0<=r<=log(8) and 0<=p<=log(8)):
            continue
        hybrid.append((v[2]/exp(r),e));reference.append((v[2]/ref[0],e));empirical.append((v[2]/exp(p),e))
    metrics=_metrics(hybrid);refm=_metrics(reference);empm=_metrics(empirical)
    coverage=len(hybrid)/len(test_all) if test_all else 0
    accepted=bool(metrics and len(hybrid)>=MIN_TEST and coverage>=MIN_COVERAGE
                  and metrics["mae_kw"]<=MAX_MAE_KW and metrics["mae_kw"]<refm["mae_kw"])
    validation={"status":"RESEARCH_ACCEPTED" if accepted else "REJECTED",
                "coverage":coverage,"common_test_points":len(hybrid),"train_points":len(train),
                "hybrid":metrics,"reference":refm,"empirical":empm}
    report.update(validation)
    report["training_domain"]={"min":low.tolist(),"max":high.tolist(),"axes":["ambient_c","supply_c","heat_kw"]}
    if accepted:
        fitted=Hybrid(model,tuple(low),tuple(high),tuple(center),tuple(scale),tuple(beta),intercept,
                      rows[cut-1].start.isoformat(),(rows[-1].start+SLOT).isoformat(),validation)
        report["model_parameters"]=asdict(fitted)
    else:
        report["reason"]="HOLDOUT_COVERAGE_OR_ERROR_GATE"
    return report

def scenario(model, rows):
    """External conditional quarter scenarios only; not a schedule optimizer."""
    if not rows or len(rows)>192:
        raise ValueError("scenario must contain 1..192 quarters")
    results=[];previous=None
    for row in rows:
        t=utc_slot(row["start"])
        if t<utc_slot(model.validated_through_utc):
            raise ValueError("scenario before validation end")
        if previous is not None and t-previous!=SLOT:
            raise ValueError("scenario gap/duplicate")
        previous=t
        mode=row["mode"]
        if mode not in {"HEAT","IDLE","DHW","DEFROST","UNKNOWN","COOL","AUX","MIXED"}:
            raise ValueError("invalid mode")
        heat=scalar(row.get("heat_kw"));override=scalar(row.get("electric_override_kw"))
        if heat is not None:
            bounded("heat_kw",heat,-20,30)
        if (mode=="HEAT" and (heat is None or heat<=0)
            or mode=="DEFROST" and heat is not None and heat>0
            or mode in {"IDLE","DHW"} and heat not in (0,None)):
            raise ValueError("mode-specific heat invalid")
        p=None
        if override is not None:
            bounded("electric_override_kw",override,0,30)
            if mode=="HEAT" and override==0:
                raise ValueError("positive heat cannot have zero electric input")
            e=override;source="EXPLICIT_INPUT"
        elif mode=="HEAT":
            a,w=scalar(row.get("ambient_c")),scalar(row.get("supply_c"))
            p=model.predict(a,w,heat) if None not in (a,w) else None
            e=p["electric_kw"] if p else None
            source="HYBRID_RESEARCH" if p else "OUTSIDE_VALIDATED_DOMAIN_OR_MISSING"
        else:
            e=None;source=f"{mode}_ELECTRICITY_UNAVAILABLE"
        results.append({"start_utc":t.isoformat(),"mode":mode,"heat_kw":heat,"electric_kwh":e*.25 if e is not None else None,
                        "source":source,"prediction":p})
    known=fsum(r["electric_kwh"] for r in results if r["electric_kwh"] is not None)
    missing=sum(r["electric_kwh"] is None for r in results)
    return {"model":model.model,"research_only":True,"actuation":False,"forecast_kind":"CONDITIONAL",
            "electrical_missing_slots":missing,"known_electric_kwh":known,
            "electric_kwh":None if missing else known,"steps":results}

def read_scenario(path):
    with open(path,encoding="utf-8-sig",newline="") as f:
        r=csv.DictReader(f)
        required={"start","mode","ambient_c","supply_c","heat_kw"}
        if not r.fieldnames or len(set(r.fieldnames))!=len(r.fieldnames) or not required<=set(r.fieldnames):
            raise ValueError("invalid scenario CSV header")
        return list(r)
