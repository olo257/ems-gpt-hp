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
from .hourly import read_hourly, backtest, issue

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
    f = sp.add_parser("hourly-backtest",help="offline hourly CO backtest (research only)")
    f.add_argument("--history",required=True); f.add_argument("--output",required=True)
    f = sp.add_parser("hourly-issue",help="offline 48h hourly CO shadow forecast")
    for name in ("history","origin","output"):
        f.add_argument("--"+name,required=True)
    args = p.parse_args(argv)
    try:
        if args.action == "fit":
            result = fit(read_history(args.history)).to_dict()
        elif args.action == "forecast":
            model = Calibration.from_dict(_json(args.model))
            state = _json(args.state)
            start = utc_slot(state.pop("start_utc"))
            result = forecast(model, ThermalState(**state), read_forecast(args.inputs), state_at=start)
        elif args.action == "hourly-backtest":
            result = backtest(read_hourly(args.history))
        elif args.action == "hourly-issue":
            result = issue(read_hourly(args.history),args.origin)
        else:
            result = run_demo()
        _write(args.output,result)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"EMS-GPT HP: {exc}",file=sys.stderr)
        return 2
    print(f"Saved {args.output}")
    return 0
