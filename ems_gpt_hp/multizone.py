"""Four-zone, shadow-only conditional hindcast; no changes to legacy forecasts.

Air temperatures are observations; posadzka is a delayed signed circuit-power
state. Effective capacities are proportional to configured floor area (a prior,
not a slab measurement). Symmetric inter-zone conductances conserve energy.
Only directly recorded complete UTC quarters qualify. Local residuals are
attribution hypotheses, never inputs to an out-of-sample simulation.
"""
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from itertools import combinations
from math import exp, isfinite
from zoneinfo import ZoneInfo
import json
import re
import numpy as np
from .learning_data import aware, quarter_at, sqltime
from .data import SLOT
from .shared_temperature import TABLE, SOURCE
from .thermal_common import (DT, HOUSE_TAUS, MIN_TRAIN, MIN_BLOCKS, HORIZONS,
    ROOM_RMSE_LIMIT, ROOM_MAX_LIMIT, MIN_IMPROVEMENT, heat_input)
from .learning_data import as_quarters
from .weather_shadow import dump

CONTRACT="THERMAL_FOUR_ZONE_RC_V1"
REVISION="FOUR_ZONE_AREA_CAPACITY_V1"
ZONES=("day","rooms","other","garage")
SENSORS=("salon","dining","room1","room2","room3","bath","garage")
GROUPS=((0,1),(2,3,4),(5,),(6,))
LINKS=tuple(combinations(range(4),2))
DEFAULT_GEOMETRY=((36.,4.),(36.,2.6),(18.,2.6),(30.,2.6))
EXTRAS=("dining","room1","room2","room3","bath")

@dataclass(frozen=True)
class ZoneSettings:
    enabled:bool=False
    extra:tuple=()
    geometry:tuple=DEFAULT_GEOMETRY
    room_areas:tuple=(12.,12.,12.)
    labels:tuple=()

    @classmethod
    def load(cls, raw):
        enabled=raw.get("thermal_multizone_enabled",False)
        if type(enabled) is not bool:raise ValueError("multizone flag")
        ids=tuple(raw.get("thermal_zone_"+k+"_entity","") for k in EXTRAS)
        if enabled and (len(set(ids))!=len(ids) or any(not isinstance(x,str) or not re.fullmatch(r"sensor\.[a-z0-9_]+",x) for x in ids)):
            raise ValueError("multizone requires five distinct configured sensors")
        config=json.loads(raw.get("thermal_zone_geometry_json",json.dumps(DEFAULT_GEOMETRY)))
        if (not isinstance(config,list) or len(config)!=4 or
            any(not isinstance(x,list) or len(x)!=2 or any(type(v) not in (int,float) or not isfinite(v) for v in x)
                or not 1<=x[0]<=500 or not 1.5<=x[1]<=10 for x in config)):
            raise ValueError("four geometry pairs [area m2, mean height m] required")
        areas=json.loads(raw.get("thermal_zone_room_areas_json","[12,12,12]"))
        if (not isinstance(areas,list) or len(areas)!=3 or
            any(type(v) not in (int,float) or not isfinite(v) or v<=0 for v in areas) or
            abs(sum(areas)-config[1][0])>.01):
            raise ValueError("three room areas must sum to room-zone floor area")
        labels=json.loads(raw.get("thermal_zone_labels_json","{}"))
        if (not isinstance(labels,dict) or not set(labels)<=set(SENSORS) or
                any(not isinstance(v,str) or not v.strip() or len(v)>80 or
                    any(ord(c)<32 for c in v) for v in labels.values())):
            raise ValueError("zone labels: known sensor roles and nonempty text up to 80 chars")
        return cls(enabled,ids,tuple(tuple(float(v) for v in p) for p in config),
                   tuple(float(v) for v in areas),tuple((k,v.strip()) for k,v in labels.items()))

    def ids(self,room,garage):
        ids=(room,*self.extra,garage)
        if self.enabled and (len(ids)!=7 or len(set(ids))!=7 or not all(ids)):
            raise ValueError("seven independent temperature sensors required")
        return ids

    def metadata(self):
        return {k:{"area_m2":a,"height_m":h,"volume_m3":a*h}
                for k,(a,h) in zip(ZONES,self.geometry)}

def zone_values(values,room_areas=(12.,12.,12.)):
    return [float(np.average([values[i] for i in g],weights=room_areas if j==1 else None))
            if all(values[i] is not None for i in g) else None for j,g in enumerate(GROUPS)]

def read_temperatures(connection,ids,start,end):
    """No additional database privileges: the shared Core table is read-only."""
    marks=",".join(["%s"]*len(ids))
    with connection() as conn,conn.cursor() as cur:
        cur.execute(f"SELECT entity_id,slot_start_utc,temperature_c,source,recorded_at_utc FROM {TABLE}"
            f" WHERE entity_id IN ({marks}) AND slot_start_utc >=%s AND slot_start_utc <%s ORDER BY slot_start_utc",
            (*ids,sqltime(start),sqltime(end)))
        out={}
        for r in cur.fetchall():
            t=aware(r["slot_start_utc"]);v=r["temperature_c"]
            if (r["entity_id"] in ids and start<=t<end and quarter_at(t)==t and
                    r["source"]==SOURCE and aware(r["recorded_at_utc"])>=t+SLOT
                    and type(v) in (float,int) and isfinite(v) and -5<=v<=55):
                out.setdefault(t,{})[r["entity_id"]]=float(v)
        return out

def track(heat,tau):
    warm=int(4*tau/DT); alpha=1-exp(-DT/tau); state=None;n=0;out=[]
    for q in heat:
        if q is None or not isfinite(q):state=None;n=0;out.append(None);continue
        if state is None:state=q
        delivered=q+(state-q)*alpha*tau/DT
        state+=alpha*(q-state)
        out.append(delivered if n>=warm else None);n+=1
    return out

def nnls(x,y):
    """Lawson-Hanson active set in normalized coordinates, bounded iterations."""
    scale=np.linalg.norm(x,axis=0)
    active=scale>1e-10
    if not np.any(active):return None
    z=x[:,active]/scale[active]
    # Require independent excitation: do not report arbitrary coefficients.
    if np.linalg.matrix_rank(z)!=z.shape[1] or np.linalg.cond(z)>1e5:return None
    n=z.shape[1];b=np.zeros(n);p=np.zeros(n,dtype=bool)
    for _ in range(10*n):
        w=z.T@(y-z@b);w[p]=-np.inf
        if np.max(w)<=1e-9:break
        p[np.argmax(w)]=True
        for _ in range(2*n):
            a=np.zeros(n);a[p]=np.linalg.lstsq(z[:,p],y,rcond=None)[0]
            if np.all(a[p]>0):b=a;break
            bad=p&(a<=0);den=b[bad]-a[bad]
            step=min(b[bad][den>0]/den[den>0],default=0.)
            b+=step*(a-b);p[b<=1e-12]=False;b[b<=1e-12]=0
        else:return None
    else:return None
    result=np.zeros(len(scale));result[active]=b/scale[active]
    return result if np.all(np.isfinite(result)) else None

# beta = 1/C_total times physical powers/coefficients. The four heat shares
# sum to one, so sum(beta_heat) identifies the shared capacity scale.
# columns per zone: heat, transmission, solar gain, internal gain, wind loss;
# shared symmetric links; optional assumed fireplace in day zone only.
def features(temp,outdoor,sun,wind,heat,fire,use_fire):
    x=np.zeros((4,26+int(use_fire)))
    for i in range(4):
        x[i,5*i:5*i+5]=(heat,outdoor-temp[i],sun/1000.,1.,wind*(outdoor-temp[i]))
    for k,(i,j) in enumerate(LINKS,20):
        x[i,k]=temp[j]-temp[i];x[j,k]=-x[i,k]
    if use_fire:x[0,-1]=fire
    return x

def physical(beta,geometry,tau,use_fire):
    inv=sum(beta[::5][:4])
    if not 1/200<=inv<=2:return None
    p=beta/inv
    losses=p[1:20:5];wind=p[4:20:5];solar=p[2:20:5];gain=p[3:20:5]
    if (not .005<=sum(losses)<=3 or sum(wind)>.1 or sum(solar)>20 or sum(gain)>10
            or sum(p[20:26])>3 or (use_fire and p[-1]>20)):return None
    area=np.array([v[0] for v in geometry]);weights=area/area.sum()
    return dict(capacity_kwh_per_k=(weights/inv).tolist(),heat_shares=p[:20:5].tolist(),
        loss_kw_per_k=losses.tolist(),wind_loss_kw_per_k_per_kmh=wind.tolist(),
        solar_kw_per_kw_m2=solar.tolist(),internal_kw=gain.tolist(),
        links_kw_per_k=p[20:26].tolist(),fireplace_kw=float(p[-1]) if use_fire else 0.,
        delay_h=tau,assumed_fireplace=use_fire,capacity_prior="FLOOR_AREA_PROPORTIONAL")

def prepare_zone_inputs(raw, radiation, end, days, minute_heat, measurements, ids):
    """Align the channels and qualify each quarter once for retries and fitting."""
    sources = {aware(r["slot_start_utc"]): r.get("outdoor_source") for r in raw}
    prepared = []
    for r in as_quarters(raw, end, days):
        rec = measurements.get(r.start, {})
        temperatures = [rec.get(entity) for entity in ids]
        sun = radiation.get(r.start, (None,))[0]
        heat = heat_input(r)
        if heat is None:
            heat = minute_heat.get(r.start)
        if heat is not None and (not isfinite(heat) or not -30 <= heat <= 30):
            heat = None
        valid = (
            all(value is not None for value in temperatures)
            and r.outdoor is not None
            and r.wind is not None
            and sources.get(r.start) != "NEIGHBOR_MEAN_15M_V1"
            and type(sun) in (int, float)
            and isfinite(sun)
            and 0 <= sun <= 1600
        )
        prepared.append((r.start, temperatures, r.outdoor, sun, r.wind, valid, heat))
    return prepared


def evaluate_zones(raw,radiation,end,days,minute_heat,measurements,ids,settings,fireplace=None,timezone="Europe/Warsaw",*,prepared=None):
    if prepared is None:
        prepared = prepare_zone_inputs(raw, radiation, end, days, minute_heat, measurements, ids)
    points=[];heat=[];coverage={k:0 for k in SENSORS}
    daily={}
    local_zone = ZoneInfo(str(timezone))
    for stamp, vals, outdoor, sun, wind, valid, power in prepared:
        for k,v in zip(SENSORS,vals):coverage[k]+=v is not None
        z=zone_values(vals,settings.room_areas)
        f=fireplace.profile(stamp) if fireplace and fireplace.enabled else 0.
        points.append((stamp,z,outdoor,sun,wind,f,valid,vals))
        heat.append(power)
        day=stamp.astimezone(local_zone).date().isoformat()
        d=daily.setdefault(day,{"direct_temperatures":0,"all_inputs":0})
        d["direct_temperatures"]+=all(v is not None for v in vals)
        d["all_inputs"]+=bool(valid and power is not None)
    out={"contract":CONTRACT,"algorithm_revision":REVISION,"research_only":True,"actuation":False,
        "accepted":False,"status":"INSUFFICIENT_HISTORY","parameters":None,"geometry":settings.metadata(),"room_areas_m2":settings.room_areas,
        "thresholds":{"training_pairs":MIN_TRAIN,"blocks_per_horizon":MIN_BLOCKS,"rmse_c":ROOM_RMSE_LIMIT,
                      "max_abs_c":ROOM_MAX_LIMIT,"minimum_improvement_pct":100*MIN_IMPROVEMENT},
        "input_sha256":sha256(dump([REVISION,settings.geometry,settings.room_areas,ids,[[p[0].isoformat(),*p[1:]] for p in points],heat,[[t.isoformat(),*v] for t,v in sorted(radiation.items())]]).encode()).hexdigest(),
        "window_end_utc":aware(end).isoformat(),"coverage":coverage,"daily_local":daily,"training_pairs":0,"validation":{}}
    # Trim empty edges only; retain every interior gap. Fixed chronological split.
    complete=[i for i,p in enumerate(points) if p[6] and heat[i] is not None]
    if not complete:return out
    a,b=complete[0],complete[-1]+1
    points=points[a:b];heat=heat[a:b];cut=int(.8*len(points))
    out["window_start_utc"]=points[0][0].isoformat()
    out["holdout_from_utc"]=points[cut][0].isoformat() if cut<len(points) else None
    weights=np.array([v[0] for v in settings.geometry]);weights/=weights.sum()
    eligible=[]
    for tau in HOUSE_TAUS:
        floor=track(heat,tau)
        use={i for i in range(cut-1) if points[i][6] and points[i+1][6] and floor[i] is not None and floor[i+1] is not None and points[i+1][0]-points[i][0]==SLOT}
        out["training_pairs"]=max(out["training_pairs"],len(use))
        if len(use)>=MIN_TRAIN:eligible.append((tau,floor,use))
    if not eligible:return out
    common=sorted(set.intersection(*(v[2] for v in eligible)))
    out["training_pairs"]=len(common)
    if len(common)<MIN_TRAIN:return out
    best=None;best_by_fire={}
    for tau,floor,_ in eligible:
        for use_fire in (False,True) if fireplace and fireplace.enabled else (False,):
            xx=[];yy=[]
            for i in common:
                _,z,o,s,w,f,*_=points[i];z=np.array(z)
                xx.append(features(z,o,s,w,floor[i],f,use_fire))
                yy.append((np.array(points[i+1][1])-z)*weights/DT)
            x=np.concatenate(xx);y=np.concatenate(yy);coef=nnls(x,y)
            if coef is None:continue
            p=physical(coef,settings.geometry,tau,use_fire)
            if p is None:continue
            err=float(np.sqrt(np.mean(((x@coef-y)/np.tile(weights,len(common)))**2)))
            candidate=(err,p,coef,floor)
            if best is None or err<best[0]:best=candidate
            if use_fire not in best_by_fire or err<best_by_fire[use_fire][0]:best_by_fire[use_fire]=candidate
    if best is None:return {**out,"status":"UNIDENTIFIABLE_PARAMETERS"}
    def score(candidate):
        _,p,coef,floor=candidate; result={}; preview=None
        for h in HORIZONS:
            n=int(h/DT);ee=[];pp=[];blocks=0;unstable=False;i=cut
            while i+n<len(points):
                if not all(points[j][6] and floor[j] is not None and points[j][0]-points[i][0]==(j-i)*SLOT for j in range(i,i+n+1)):
                    i+=1;continue
                z=np.array(points[i][1]);initial=z.copy();block_err=[];block_base=[]
                for j in range(i,i+n):
                    _,_,o,s,w,f,*_=points[j]
                    z=z+DT*(features(z,o,s,w,floor[j],f,p["assumed_fireplace"])@coef)/weights
                    if not np.all(np.isfinite(z)) or np.any(z< -5) or np.any(z>55):unstable=True;break
                    obs=np.array(points[j+1][1]);block_err.append(z-obs);block_base.append(initial-obs)
                if unstable:break
                ee.extend(block_err);pp.extend(block_base);blocks+=1;i+=n+1
            result[str(h)]={"blocks":blocks,"unstable":unstable,"zones":{}}
            if ee:
                e=np.array(ee);base=np.array(pp)
                for k,z in enumerate(ZONES):
                    result[str(h)]["zones"][z]={"rmse_c":float(np.sqrt(np.mean(e[:,k]**2))),"max_abs_c":float(np.max(np.abs(e[:,k]))),"persistence_rmse_c":float(np.sqrt(np.mean(base[:,k]**2)))}
        return result
    err,p,coef,floor=best;val=score(best);out.update(validation=val,candidate_parameters=p,training_rmse_c_per_h=err)
    out["fireplace_comparison"]={str(k):{"training_rmse_c_per_h":v[0],"validation":score(v)} for k,v in best_by_fire.items()}
    for i in range(len(points)-2,0,-1):
        if not (points[i][6] and points[i+1][6] and floor[i] is not None and points[i+1][0]-points[i][0]==SLOT):continue
        _,z,o,s,w,f,*_=points[i];z=np.array(z)
        change=(features(z,o,s,w,floor[i],f,p["assumed_fireplace"])@coef)/weights
        pred=z+DT*change;actual=np.array(points[i+1][1])
        residual=(actual-pred)/DT*np.array(p["capacity_kwh_per_k"])
        out["latest"]={"slot_utc":points[i+1][0].isoformat(),"actual_c":actual.tolist(),"model_c":pred.tolist(),
            "heat_kw":(floor[i]*np.array(p["heat_shares"])).tolist(),
            "loss_kw":((np.array(p["loss_kw_per_k"])+w*np.array(p["wind_loss_kw_per_k_per_kmh"]))*(z-o)).tolist(),
            "circuit_kw":heat[i],"unexplained_residual_kw":residual.tolist(),
            "residual_interpretation":"POST_HOC_NOT_MEASURED_FIRE_OR_WINDOW",
            "day_event_hint":("POSSIBLE_LOCAL_HEAT_GAIN" if residual[0]>.5 and residual[0]-max(abs(residual[1:]))>.5
                else "POSSIBLE_LOCAL_HEAT_LOSS" if residual[0]<-.5 and -residual[0]-max(abs(residual[1:]))>.5
                else "UNCLASSIFIED")}
        break
    if any(v["unstable"] for v in val.values()):out["status"]="UNSTABLE_HOLDOUT"
    elif any(v["blocks"]<MIN_BLOCKS for v in val.values()):out["status"]="INSUFFICIENT_HOLDOUT"
    elif any(m["rmse_c"]>ROOM_RMSE_LIMIT or m["max_abs_c"]>ROOM_MAX_LIMIT or m["persistence_rmse_c"]<=0 or m["rmse_c"]>(1-MIN_IMPROVEMENT)*m["persistence_rmse_c"] for v in val.values() for m in v["zones"].values()):
        out["status"]="HOLDOUT_REJECTED"
    else:out.update(status="RESEARCH_ACCEPTED",accepted=True,parameters=p)
    return out
