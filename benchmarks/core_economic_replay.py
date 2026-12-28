"""Bounded synthetic full-horizon workload; no real household data."""
import argparse
from datetime import datetime,timedelta
from pathlib import Path
import json
import platform
import time

from ems_gpt_hp.core_economic_replay import Reference


def fixture(n=192):
    # Active BUY and wide SOC frontier. No fictitious historical savings.
    rows=[]; flows=[]
    for i in range(n):
        buy=i%96<24
        load=.3 if i%4 else .6
        price=.35 if buy else .9
        # Economic grid-feed here explicitly permits non-battery grid load;
        # all-zero battery path is feasible and all positive buying costs money.
        rows.append(dict(slot_start_utc=(datetime(2026,1,1)+timedelta(minutes=15*i)).isoformat(),
                         forecast_pv_total_kwh=0.,forecast_load_kwh=load-.1,
                         forecast_heat_pump_load_kwh=.1,price_buy_pln_kwh=price,
                         price_sell_pln_kwh=.2,buy_window=buy,sale_window=False,economic_grid_feed=True))
        flows.append(dict(soc_start_pct=40.,soc_end_pct=40.,grid_charge_kwh=0.,grid_load_kwh=load,
                          battery_sell_kwh=0.,pv_export_kwh=0.,pv_to_bat_kwh=0.,battery_to_load_kwh=0.,pv_curtail_kwh=0.))
    p=dict(rows=rows,initial_soc_pct=40.,capacity_kwh=15.,reserve_pct=15.,eta_c=.9,eta_d=.95,
           degradation=.08,min_margin=.05,max_power_kw=5.,slot_minutes=15,sale_floor_pct=[15.]*n,
           terminal_soc_pct=40.,soc_step_pct=.1,max_soc_pct=100.,minimum_soc_targets=None,
           hard_target_indices=None,target_due_indices=None,required_soc_pcts=[15.]*n,battery_sales_enabled=True,
           allow_terminal_shortfall=False,max_grid_import_kw=12.,grid_charge_caps=None,minimum_grid_charge_kwh=0.,
           allow_buy_target_shortfall=False,economic_target_selection=True,forbid_reserve_grid_load=False,
           preserve_buy_alternatives=True,full_volume_soc_caps=None)
    return p,flows


def run(n=192):
    p,flows=fixture(n);start=time.perf_counter()
    report=Reference(p).solve(flows)
    elapsed=time.perf_counter()-start
    assert abs(report["gap_equal_soc_pln"])<1e-5 and abs(report["gap_policy_pln"])<1e-5,report
    return dict(data="SYNTHETIC_ONLY",architecture=platform.machine(),slots=n,
                elapsed_seconds=round(elapsed,4),objective_pln=report["archived_objective_pln"],
                equal_soc_gap_pln=report["gap_equal_soc_pln"],policy_gap_pln=report["gap_policy_pln"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--expect-arch",default=platform.machine())
    parser.add_argument("--output",required=True)
    args=parser.parse_args()
    if args.expect_arch!=platform.machine():raise SystemExit("Architecture mismatch")
    result=run()
    Path(args.output).write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result))
