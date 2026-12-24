"""Exploratory one-node room response. NOT calibration of the physical model.

Five-minute averaged flow*delta-T is a signed hydronic proxy, not delivered
room heat. PV AC output is a solar covariate, not irradiance. Room observations
are interval averages, not boundary temperatures. Thus never infer actual
building heat capacity, loss coefficient or comfort assurance from this fit.
"""
from __future__ import annotations
from math import sqrt
from statistics import mean
import numpy as np
from .data import SLOT

def _features(r,room):
    if (r.mode in {"UNKNOWN","DHW","AUX","COOL","MIXED"} or
        None in (r.garden,r.signed_water_proxy_kw,r.pv,r.wind,room)):
        return None
    d=r.garden-room
    return (d,d*r.wind,r.signed_water_proxy_kw,r.pv/1000,1.0)

def _pair(a,b):
    return b.start-a.start==SLOT and a.room is not None and b.room is not None and _features(a,a.room) is not None

def pilot(rows):
    if len(rows)<2 or any(b.start-a.start!=SLOT for a,b in zip(rows,rows[1:])):
        raise ValueError("contiguous quarter grid required")
    cut=int(.8*len(rows))
    train=[(a,b) for a,b in zip(rows[:cut],rows[1:cut]) if _pair(a,b)]
    valid=[(a,b) for a,b in zip(rows[cut:],rows[cut+1:]) if _pair(a,b)]
    report={"research_only":True,"actuation":False,"status":"UNAVAILABLE",
            "physical_calibration_accepted":False,"reason":"SHORT_HISTORY_AND_PROXY_INPUTS",
            "training_pairs":len(train),"eligible_holdout_pairs":len(valid),
            "inputs":"PV_AC_COVARIATE_AND_SIGNED_HYDRONIC_PROXY",
            "room_temperature_semantics":"INTERVAL_MEAN"}
    if len(train)<96:
        return report
    x=np.asarray([_features(a,a.room) for a,b in train])
    y=np.asarray([(b.room-a.room)/.25 for a,b in train])
    scale=np.linalg.norm(x,axis=0)
    if np.any(scale<1e-8):
        return {**report,"reason":"INSUFFICIENT_EXCITATION"}
    z=x/scale
    # Regularized fit; no claim that coefficients are physical parameters.
    try:
        coef=np.linalg.solve(z.T@z+.02*np.eye(z.shape[1]),z.T@y)/scale
    except np.linalg.LinAlgError:
        return {**report,"reason":"SINGULAR_MODEL"}
    # Disjoint 6h forward blocks. Measured thermal/weather inputs are supplied,
    # no measured future room temperatures used for recursion.
    blocks=[];block=[]
    for a,b in valid:
        if block and (block[-1][1].start!=a.start or len(block)==24):
            if len(block)==24:
                blocks.append(block)
            block=[]
        block.append((a,b))
    if len(block)==24:
        blocks.append(block)
    if not blocks:
        return {**report,"reason":"NO_COMPLETE_SIX_HOUR_HOLDOUT_BLOCK"}
    err=[];persistence=[]
    for block in blocks:
        room=initial=block[0][0].room
        for a,b in block:
            room+=.25*float(np.asarray(_features(a,room))@coef)
            if not -5<=room<=55:
                return {**report,"reason":"UNSTABLE_FORWARD_MODEL"}
            err.append(room-b.room)
            persistence.append(initial-b.room)
    rmse=lambda e:sqrt(mean(v*v for v in e))
    return {**report,"status":"EXPLORATORY_ONLY","validation_blocks":len(blocks),
            "validation_quarters":len(err),"room_rmse_c":rmse(err),
            "persistence_rmse_c":rmse(persistence),"max_abs_c":max(map(abs,err)),
            "physical_signs_plausible":bool(coef[0]>=0 and coef[1]>=0 and coef[2]>=0 and coef[3]>=0)}
