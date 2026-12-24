"""Deterministic synthetic fixture. Never interpreted as real Panasonic data."""
from __future__ import annotations
from datetime import datetime, timezone
from math import sin, cos, pi, exp
from .physics import ThermalParameters, ThermalState, Weather, advance
from .data import Observation, ForecastInput, SLOT
from .calibration import fit
from .forecast import forecast

def synthetic(days=32):
    p = ThermalParameters(loss_kw_k=.16, wind_loss_kw_k_per_kmh=.0018,
                          room_capacity_kwh_k=8.5, mass_coupling_kw_k=.65,
                          internal_gain_kw=.32, solar_gain_kw_per_kwm2=1.3,
                          slow_solar_gain_kw_per_kwm2=.65, water_capacity_kwh_k=.48,
                          emitter_kw_k_n=.23)
    state = ThermalState(21.3, 32, 21.3, 0)
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    rows, states, inputs = [], [], []
    for i in range(days*96+1):
        h = i/4
        hour = h%24
        out = 3 + 5*sin(2*pi*h/(24*6.7)) + 3*sin(2*pi*(hour-8)/24) + 1.2*sin(h/21)
        wind = 10 + 5*sin(h/7) + 3*cos(h/11)
        irr = max(0, sin(pi*(hour-7)/10)) * (450+180*sin(h/73)) if 7 <= hour <= 17 else 0
        weather = Weather(out, wind, irr)
        idle = i%96 in range(52,56) or (i//96)%4==0 and i%96 in range(3,7)
        q = 0 if idle else max(.6, .18*(21-out)+.45*sin(h*.37)+.33*cos(h*.13)
                                + .65*(21.3-state.room_c))
        mode = "IDLE" if idle else "HEAT"
        # Fully synthetic COP relation; not an OEM curve or a real measurement.
        cop = exp(1.47+.022*out-.012*(state.water_c-32)-.035*q)
        pel = .036 if idle else q/cop
        when = start + i*SLOT
        states.append(state)
        rows.append(Observation(when,state.room_c,state.water_c,out,wind,irr,q,pel,mode))
        inputs.append(ForecastInput(when,out,wind,irr,q,mode))
        state = advance(p,state,weather,q).state
    return p, rows, states, inputs


def run_demo():
    _, rows, states, inputs = synthetic()
    i = len(rows)-193
    model = fit(rows[:i+1], data_origin="SYNTHETIC")
    result = forecast(model, states[i], inputs[i:i+192], state_at=inputs[i].start)
    predicted = result["steps"]
    truth = states[i+1:i+193]
    room_rmse = (sum((x["room_end_c"]-y.room_c)**2 for x,y in zip(predicted,truth))/192)**.5
    electrical_truth = sum(x.electric_kw*.25 for x in rows[i:i+192])
    forecast_known_truth = sum(r.electric_kw*.25 for r,s in zip(rows[i:i+192],predicted)
                               if s["electric_kwh"] is not None)
    return {"notice":"SYNTHETIC ONLY; not a measured home or OEM model",
            "model":model.to_dict(),"forecast":result,
            "evaluation":{"room_48h_rmse_c":room_rmse,"truth_electric_kwh":electrical_truth,
                          "truth_known_slots_electric_kwh":forecast_known_truth,
                          "known_slots_error_kwh":result["known_electric_kwh"]-forecast_known_truth}}
