"""Two-zone conditional thermal research. No actuator, no future weather substitution.

Two lumped temperatures, symmetric conductive exchange and an unknown fixed
share of the measured total hydronic power. A fixed split is an effective
assumption, not a measurement of a garage circuit or flow. RH is diagnostic.
"""
from datetime import timedelta
from hashlib import sha256
from math import isfinite, sqrt
import numpy as np
from .data import SLOT
from .learning_data import as_quarters, aware
from .shared_temperature import ESTIMATED_SOURCE
from .weather_shadow import dump
from .thermal_calibration import (TWO_ZONE_CONTRACT, DT, TAUS, MIN_TRAIN, HORIZONS,
    MIN_BLOCKS, ROOM_RMSE_LIMIT, ROOM_MAX_LIMIT, MIN_IMPROVEMENT, _track, _forcing, heat_input)

AREAS={"home_m2":90,"garage_m2":30}  # reporting only; not a prior on capacity or heat split


def _valid(v,lo,hi):
    return v is not None and not isinstance(v,(bool,str,bytes)) and isfinite(v) and lo<=v<=hi


def _vector(home,garage,force):
    t,wind,sun,heat=force[:4]
    return np.array([t-home,wind*(t-home),garage-home,sun,1.,heat,*force[4:]]), np.array([t-garage,wind*(t-garage),home-garage,sun,1.,heat])


def _solve(x,y,*,zero_heat=False,diagnostics=None):
    """OLS with rank/conditioning tests; garage zero-direct-heat is a candidate."""
    def reject(reason):
        if diagnostics is not None:diagnostics[reason]=diagnostics.get(reason,0)+1
        return None
    if zero_heat:
        cols=[i for i in range(x.shape[1]) if i!=5]
    else:cols=list(range(x.shape[1]))
    a=x[:,cols];scale=np.linalg.norm(a,axis=0)
    if np.any(scale<1e-8):return reject("NO_FEATURE_VARIATION")
    fit,_,rank,s=np.linalg.lstsq(a/scale,y,rcond=None)
    if rank!=len(cols) or s[-1]<=0 or s[0]/s[-1]>1e4:return reject("RANK_OR_CONDITION")
    coef=np.zeros(x.shape[1]);coef[cols]=fit/scale
    # Round-off around exact zero is not a negative heat loss.
    coef[abs(coef)<1e-10]=0
    if np.any(coef<0) or coef[2]<=0:return reject("NONPHYSICAL_COEFFICIENT")
    return coef,float(s[0]/s[-1])


def _fit(pairs,tau,diagnostics=None):
    def reject(reason):
        if diagnostics is not None:diagnostics[reason]=diagnostics.get(reason,0)+1
    xh=np.stack([r[0] for r in pairs]);xg=np.stack([r[1] for r in pairs])
    yh=np.array([r[2] for r in pairs]);yg=np.array([r[3] for r in pairs])
    h=_solve(xh,yh,diagnostics=diagnostics)
    if h is None:return None
    hc,hn=h;best=None
    for zero in (False,True):
        g=_solve(xg,yg,zero_heat=zero,diagnostics=diagnostics)
        if g is None:continue
        gc,gn=g
        # Both exchange rates describe the same physical K. Power fractions
        # must sum to one; that identity fixes the absolute capacity scale.
        denom=hc[5]/hc[2]+gc[5]/gc[2]
        if denom<=0:reject("NONPOSITIVE_EXCHANGE_SCALE");continue
        k=1/denom;ch=k/hc[2];cg=k/gc[2];fraction=gc[5]*cg
        p={"home_capacity_kwh_k":ch,"garage_capacity_kwh_k":cg,
           "home_loss_kw_k":hc[0]*ch,"garage_loss_kw_k":gc[0]*cg,
           "exchange_kw_k":k,"garage_heat_fraction":fraction,"floor_delay_h":tau,
           "home_wind_kw_k_per_kmh":hc[1]*ch,"garage_wind_kw_k_per_kmh":gc[1]*cg,
           "home_solar_kw_per_kwm2":hc[3]*ch,"garage_solar_kw_per_kwm2":gc[3]*cg,
           "home_internal_gain_kw":hc[4]*ch,"garage_internal_gain_kw":gc[4]*cg}
        if len(hc)==7:p["fireplace_gain_kw"]=hc[6]*ch
        bounds={"home_capacity_kwh_k":(.5,200),"garage_capacity_kwh_k":(.1,100),
          "home_loss_kw_k":(.005,3),"garage_loss_kw_k":(.002,3),"exchange_kw_k":(.001,3),
          "garage_heat_fraction":(0,1),"floor_delay_h":(.5,6)}
        for z in ("home","garage"):
            bounds.update({z+"_wind_kw_k_per_kmh":(0,.1),z+"_solar_kw_per_kwm2":(0,20),
                           z+"_internal_gain_kw":(0,10)})
        if len(hc)==7:bounds["fireplace_gain_kw"]=(0,20)
        if any(not _valid(p[key],*limit) for key,limit in bounds.items()):
            for key,limit in bounds.items():
                if not _valid(p[key],*limit):reject("OUT_OF_BOUNDS_"+key.upper())
            continue
        err=float(np.mean((xh@hc-yh)**2+(xg@gc-yg)**2))
        if best is None or err<best[0]:best=(err,p,max(hn,gn))
    return best


def _matrix(f,p):
    t,w,s,q=f[:4];k=p["exchange_kw_k"];a=p["garage_heat_fraction"]
    ah=p["home_loss_kw_k"]+w*p["home_wind_kw_k_per_kmh"]
    ag=p["garage_loss_kw_k"]+w*p["garage_wind_kw_k_per_kmh"]
    ch=p["home_capacity_kwh_k"];cg=p["garage_capacity_kwh_k"]
    home=(ah*t+s*p["home_solar_kw_per_kwm2"]+p["home_internal_gain_kw"]+q*(1-a)
          +(p.get("fireplace_gain_kw",0)*f[4] if len(f)==5 else 0))/ch
    garage=(ag*t+s*p["garage_solar_kw_per_kwm2"]+p["garage_internal_gain_kw"]+q*a)/cg
    return np.array([[-(ah+k)/ch,k/ch],[k/cg,-(ag+k)/cg]]),np.array([home,garage])


def step_two(temperatures,fa,fb,p):
    """Trapezoid integration: heat exchanged cancels in the combined balance."""
    aa,ba=_matrix(fa,p);ab,bb=_matrix(fb,p);eye=np.eye(2)
    return np.linalg.solve(eye-DT/2*ab,(eye+DT/2*aa)@temperatures+DT/2*(ba+bb))


def _score(rows,garage,forcing,cut,p,hours):
    n=hours*4;i=cut;errors=[];base=[];terminal=[];blocks=0
    while i+n<len(rows):
        if any(rows[j].room is None or garage[j] is None or forcing[j] is None for j in range(i,i+n+1)):
            i+=1;continue
        initial=np.array([rows[i].room,garage[i]]);pred=initial.copy();block=[]
        for j in range(i,i+n):
            pred=step_two(pred,forcing[j],forcing[j+1],p)
            if not np.isfinite(pred).all() or np.any(pred < -30) or np.any(pred>55):
                return {"blocks":blocks,"quarters":len(errors),"unstable":True}
            target=np.array([rows[j+1].room,garage[j+1]])
            block.append(pred-target);base.append(initial-target)
        errors.extend(block);terminal.append(np.abs(block[-1]));blocks+=1;i+=n+1
    result={"blocks":blocks,"quarters":len(errors)}
    if errors:
        err=np.array(errors);ref=np.array(base);last=np.array(terminal)
        for k,z in enumerate(("home","garage")):
            result[z]={"rmse_c":float(np.sqrt(np.mean(err[:,k]**2))),
                "persistence_rmse_c":float(np.sqrt(np.mean(ref[:,k]**2))),
                "max_abs_c":float(np.max(np.abs(err[:,k]))),"terminal_mae_c":float(np.mean(last[:,k]))}
    return result


def evaluate_two_zone(raw,climate,radiation,end,days,cutover,minute_heat=None,*,fireplace=None):
    """Fixed chronological split, separate contract, no pre-move garage values."""
    end=aware(end);cutover=aware(cutover);start=max(cutover,end-timedelta(days=days))
    raw=[dict(r) for r in raw if start<=aware(r["slot_start_utc"])<end]
    for r in raw:
        for channel in ("room","outdoor"):
            if r.get(channel+"_source")==ESTIMATED_SOURCE:r[channel]=None
    raw_by_time={aware(r["slot_start_utc"]):r for r in raw}
    # Explicit timeline includes missing early rows, rather than silently dropping them.
    if start<end and not any(aware(r["slot_start_utc"])==start for r in raw):
        raw=[{"slot_start_utc":start},*raw]
    rows=as_quarters(raw,end,days);gh=[climate.get(r.start,{}) for r in rows]
    garage=[v.get("temperature") if _valid(v.get("temperature"),-30,55) else None for v in gh]
    humidity=[v.get("humidity") if _valid(v.get("humidity"),0,100) else None for v in gh]
    values=[radiation.get(r.start,(None,None))[0] for r in rows]
    minute_heat=minute_heat or {};inputs=[]
    for r in rows:
        h=heat_input(r)
        if h is None:h=minute_heat.get(r.start)
        inputs.append(h if _valid(h,-30,30) else None)
    enabled=fireplace is not None and fireplace.enabled
    profiles=[fireplace.profile(r.start) if enabled else None for r in rows]
    fp=fireplace.metadata() if enabled else None
    payload=[TWO_ZONE_CONTRACT,cutover.isoformat(),fp,[[r.start.isoformat(),r.room,r.outdoor,r.wind,r.mode,
          u,g,rh,profile,raw_by_time.get(r.start,{}).get("source"),
          raw_by_time.get(r.start,{}).get("room_source"),raw_by_time.get(r.start,{}).get("outdoor_source"),
          *radiation.get(r.start,(None,None))] for r,u,g,rh,profile in zip(rows,inputs,garage,humidity,profiles)]]
    result={"contract":TWO_ZONE_CONTRACT,"research_only":True,"actuation":False,"accepted":False,
      "status":"INSUFFICIENT_HISTORY","parameters":None,"training_pairs":0,"validation":{},
      "window_start_utc":start.isoformat(),"window_end_utc":end.isoformat(),"garage_from_utc":cutover.isoformat(),
      "input_sha256":sha256(dump(payload).encode()).hexdigest(),"history_quarters":len(rows),
      "garage_temperature_quarters":sum(x is not None for x in garage),"garage_humidity_quarters":sum(x is not None for x in humidity),
      "paired_temperature_quarters":sum(r.room is not None and r.outdoor is not None and g is not None for r,g in zip(rows,garage)),
      "heat_input_quarters":sum(x is not None for x in inputs),"radiation_quarters":sum(x is not None for x in values),
      "thresholds":{"training_pairs":MIN_TRAIN,"blocks_per_horizon":MIN_BLOCKS,"rmse_c":ROOM_RMSE_LIMIT,
        "max_abs_c":ROOM_MAX_LIMIT,"minimum_improvement_pct":100*MIN_IMPROVEMENT},
      "validation_kind":"CONDITIONAL_TWO_ZONE_HINDCAST","fireplace":fp,
      "usable_input_quarters":sum(r.room is not None and r.outdoor is not None and r.wind is not None
          and g is not None and u is not None and type(v) in (int,float) and isfinite(v) and 0<=v<=1600
          for r,g,u,v in zip(rows,garage,inputs,values)),
      "fit_diagnostics":{},
      "heat_split_assumption":"FIXED_EFFECTIVE_HYDRONIC_SHARE_NOT_MEASURED"}
    last=max((i+1 for i,v in enumerate(values) if v is not None),default=0)
    if not last:return {**result,"status":"MISSING_RADIATION" if rows else "INSUFFICIENT_HISTORY"}
    rows,garage,values,inputs,profiles=[x[:last] for x in (rows,garage,values,inputs,profiles)]
    cut=int(.8*len(rows))
    if cut<MIN_TRAIN or len(rows)-cut<2*96+2:return result
    result["holdout_from_utc"]=rows[cut].start.isoformat()
    candidates=[]
    for tau in TAUS:
        track=_track(rows,tau,inputs)
        force=[_forcing(r,v,t,profiles[i]) for i,(r,v,t) in enumerate(zip(rows,values,track))]
        vectors=[_vector(r.room,g,f) if r.room is not None and g is not None and f is not None else None
                 for r,g,f in zip(rows,garage,force)]
        pairs={}
        for i in range(cut-1):
            if vectors[i] is None or vectors[i+1] is None:continue
            a,b=vectors[i];c,d=vectors[i+1]
            pairs[i]=((a+c)/2,(b+d)/2,(rows[i+1].room-rows[i].room)/DT,(garage[i+1]-garage[i])/DT)
        result["training_pairs"]=max(result["training_pairs"],len(pairs))
        if len(pairs)>=MIN_TRAIN:candidates.append((tau,force,pairs))
    common=set.intersection(*(set(p) for _,_,p in candidates)) if candidates else set()
    if len(common)<MIN_TRAIN:
        result["fit_diagnostics"]["COMMON_PAIRS_INSUFFICIENT"]=1
        return {**result,"status":"INSUFFICIENT_VALID_HISTORY"}
    best=None
    for tau,force,pairs in candidates:
        fit=_fit([pairs[i] for i in sorted(common)],tau,result["fit_diagnostics"])
        if fit is not None and (best is None or fit[0]<best[0]):best=(*fit,force)
    if best is None:return {**result,"status":"UNIDENTIFIABLE_PARAMETERS"}
    _,p,cond,force=best
    val={str(h):_score(rows,garage,force,cut,p,h) for h in HORIZONS}
    result.update(validation=val,training_pairs=len(common),condition_number=cond)
    if any(v.get("unstable") for v in val.values()):return {**result,"status":"UNSTABLE_HOLDOUT"}
    if any(v["blocks"]<MIN_BLOCKS for v in val.values()):return {**result,"status":"INSUFFICIENT_HOLDOUT"}
    for v in val.values():
        for z in ("home","garage"):
            m=v[z]
            if (m["rmse_c"]>ROOM_RMSE_LIMIT or m["max_abs_c"]>ROOM_MAX_LIMIT or m["persistence_rmse_c"]<=0
                    or m["rmse_c"]>(1-MIN_IMPROVEMENT)*m["persistence_rmse_c"]):
                return {**result,"status":"HOLDOUT_REJECTED"}
    return {**result,"status":"RESEARCH_ACCEPTED","accepted":True,"parameters":p}
