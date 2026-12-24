"""Offline CSV/JSON interface. No network interaction."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
import tempfile
import os
from . import __version__
from .calibration import Calibration, fit
from .data import read_forecast, read_history, utc_slot
from .forecast import forecast
from .physics import ThermalState
from .demo import run_demo
from .hourly import read_quarters as read_hp_quarters, backtest, issue
from .catalog import profile
from .telemetry import prepare, read_quarters, write_quarters, quality, defrost_events
from .hybrid import calibrate, Hybrid, scenario, read_scenario
from .house_pilot import pilot

def _json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f, parse_constant=lambda v: (_ for _ in ()).throw(ValueError(f"invalid JSON number {v}")))

def _write(path, result):
    dest = Path(path)
    if not dest.parent.is_dir():
        raise ValueError(f"output directory not found: {dest.parent}")
    encoded = json.dumps(result, indent=2, allow_nan=False, ensure_ascii=False)+"\n"
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=dest.parent,
                                         delete=False, prefix=".ems-hp-") as f:
            name = f.name
            f.write(encoded)
        os.replace(name, dest)
    finally:
        if name is not None and os.path.exists(name):
            os.unlink(name)

def main(argv=None):
    p = argparse.ArgumentParser(description="EMS-GPT HP offline shadow research")
    p.add_argument("--version", action="version", version=__version__)
    sp = p.add_subparsers(dest="action",required=True)
    f = sp.add_parser("fit",help="fit model from offline history CSV")
    f.add_argument("--history",required=True); f.add_argument("--output",required=True)
    f = sp.add_parser("forecast",help="simulate externally supplied thermal schedule (up to 192 slots)")
    for name in ("model","state","inputs","output"):
        f.add_argument("--"+name,required=True)
    f = sp.add_parser("demo",help="synthetic validation including 48h forecast")
    f.add_argument("--output",required=True)
    f = sp.add_parser("quarter-hour-backtest",aliases=["hourly-backtest"],help="offline 15-minute CO backtest (research only)")
    f.add_argument("--history",required=True); f.add_argument("--output",required=True)
    f = sp.add_parser("quarter-hour-issue",aliases=["hourly-issue"],help="offline 48h quarter-hour CO shadow forecast")
    for name in ("history","origin","output"):
        f.add_argument("--"+name,required=True)
    f = sp.add_parser("catalog",help="exact model nominal performance")
    f.add_argument("--model",default="KIT-WC07K3E5");f.add_argument("--output",required=True)
    f = sp.add_parser("prepare-quarters",help="offline Recorder export to synchronized quarter summaries")
    for name in ("numeric","events","start","end","output"):
        f.add_argument("--"+name,required=True)
    f.add_argument("--quality-output")
    f = sp.add_parser("hybrid-fit",help="chronological conditional COP calibration")
    f.add_argument("--history",required=True);f.add_argument("--output",required=True)
    f.add_argument("--model",default="KIT-WC07K3E5")
    f = sp.add_parser("hybrid-scenario",help="conditional quarter scenario, no optimizer or commands")
    for name in ("model","inputs","output"):
        f.add_argument("--"+name,required=True)
    f = sp.add_parser("house-pilot",help="exploratory room-temperature response")
    f.add_argument("--history",required=True);f.add_argument("--output",required=True)
    args = p.parse_args(argv)
    try:
        if args.action == "fit":
            result = fit(read_history(args.history)).to_dict()
        elif args.action == "forecast":
            model = Calibration.from_dict(_json(args.model))
            state = _json(args.state)
            start = utc_slot(state.pop("start_utc"))
            result = forecast(model, ThermalState(**state), read_forecast(args.inputs), state_at=start)
        elif args.action in ("quarter-hour-backtest", "hourly-backtest"):
            result = backtest(read_hp_quarters(args.history))
        elif args.action in ("quarter-hour-issue", "hourly-issue"):
            result = issue(read_hp_quarters(args.history),args.origin)
        elif args.action == "catalog":
            result = profile(args.model)
        elif args.action == "prepare-quarters":
            if args.quality_output and Path(args.output).resolve()==Path(args.quality_output).resolve():
                raise ValueError("CSV and quality paths must differ")
            events=_json(args.events)
            rows=prepare(_json(args.numeric),events,args.start,args.end)
            write_quarters(args.output,rows)
            if args.quality_output:
                _write(args.quality_output,{**quality(rows),"defrost_events":defrost_events(events,args.start,args.end)})
            print(f"Saved {args.output}")
            return 0
        elif args.action == "hybrid-fit":
            result = calibrate(read_quarters(args.history),args.model)
        elif args.action == "hybrid-scenario":
            raw=_json(args.model)
            model=Hybrid.from_dict(raw.get("model_parameters",raw))
            result = scenario(model,read_scenario(args.inputs))
        elif args.action == "house-pilot":
            result=pilot(read_quarters(args.history))
        else:
            result = run_demo()
        _write(args.output,result)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"EMS-GPT HP: {exc}",file=sys.stderr)
        return 2
    print(f"Saved {args.output}")
    return 0
