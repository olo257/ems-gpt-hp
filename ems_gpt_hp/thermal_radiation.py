"""Past satellite irradiance, separate from weather forecast snapshots.

Open-Meteo Satellite Radiation API. Native backward interval means; overlap
weighting preserves energy without inventing instantaneous 15-minute points.
Only fully covered closed quarters are accepted. Nothing falls back to PV.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from math import isfinite
from urllib.parse import urlencode
from urllib.request import Request, build_opener
from . import __version__
from .learning_data import NoRedirect, quarter_at
from .weather_shadow import dump
import json

UTC = timezone.utc
ENDPOINT="https://satellite-api.open-meteo.com/v1/archive"
MODEL="satellite_radiation_seamless"
SOURCE="OPEN_METEO_SATELLITE_NATIVE_V1"
MAX_BODY=2*1024*1024
# Allow time for the operational satellite feeds. Late nulls are retried.
GRACE=timedelta(hours=3)


def site_key(settings):
    return sha256(dump([SOURCE,MODEL,settings.latitude,settings.longitude]).encode()).hexdigest()


def parse(raw, start, end):
    """Return {UTC quarter: (mean W/m², native seconds, raw hash)}."""
    if type(raw) is not bytes or not 0<len(raw)<=MAX_BODY:raise ValueError("radiation envelope")
    payload=json.loads(raw)
    if type(payload.get("utc_offset_seconds")) is not int or payload["utc_offset_seconds"] != 0:raise ValueError("not UTC")
    units=payload["hourly_units"]
    if units.get("time")!="unixtime" or units.get("shortwave_radiation")!="W/m²":raise ValueError("radiation units")
    h=payload["hourly"];times=h["time"];means=h["shortwave_radiation"]
    if not isinstance(times,list) or not isinstance(means,list) or len(times)!=len(means) or not 2<=len(times)<=14_400:
        raise ValueError("radiation array bounds")
    if any(type(t) is not int for t in times):raise ValueError("invalid source times")
    dt=times[1]-times[0]
    if dt not in {600,900,1800,3600} or any(t%dt for t in times) or any(b-a!=dt for a,b in zip(times,times[1:])):
        raise ValueError("nonuniform native grid")
    lo,hi=int(start.timestamp()),int(end.timestamp())
    if lo%900 or hi%900 or not 0<hi-lo<=90*86400:raise ValueError("radiation window")
    totals={};coverage={}
    for t,v in zip(times,means):
        # Timestamp is END of source averaging period. Never consume a source
        # interval straddling cutoff, even if part of it is inside a quarter.
        if t<=lo or t>hi:continue
        if v is None:continue
        if type(v) not in (int,float) or not isfinite(v) or not 0<=v<=1600:
            raise ValueError("invalid radiation value")
        a=max(lo,t-dt)
        while a<t:
            q=a//900*900;b=min(q+900,t);width=b-a
            totals[q]=totals.get(q,0.)+v*width;coverage[q]=coverage.get(q,0)+width
            a=b
    digest=sha256(raw).hexdigest()
    return {datetime.fromtimestamp(q,UTC):(totals[q]/900,dt,digest)
            for q,c in coverage.items() if c==900}


class Satellite:
    def __init__(self,opener=None):
        self.opener=opener or build_opener(NoRedirect()).open

    def fetch(self,settings,start,end,days):
        if not 14<=days<=90:raise ValueError("radiation history days")
        params=dict(latitude=settings.latitude,longitude=settings.longitude,
                    models=MODEL,temporal_resolution="native",hourly="shortwave_radiation",
                    past_days=days,forecast_days=1,timezone="GMT",timeformat="unixtime")
        req=Request(ENDPOINT+"?"+urlencode(params),headers={"Accept":"application/json","User-Agent":"EMS-GPT-HP/"+__version__})
        with self.opener(req,timeout=20) as response:
            if response.status!=200 or response.geturl().split("?",1)[0]!=ENDPOINT:
                raise ValueError("radiation response origin")
            raw=response.read(MAX_BODY+1)
        return parse(raw,start,end)
