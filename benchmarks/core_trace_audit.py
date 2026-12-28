"""Synthetic timing and correctness only. No production data."""
import argparse
import copy
import json
import platform
import time
from pathlib import Path
from benchmarks.core_trace_archive import source, ATTEMPT, RUN
from ems_gpt_hp.core_trace_audit import audit_trace

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--expect-arch",default=platform.machine())
    parser.add_argument("--output",required=True)
    args=parser.parse_args()
    if args.expect_arch!=platform.machine():raise SystemExit("Architecture mismatch")
    p=source(192,1)
    rows=p["stages"][1]["rows"]
    for r in p["stages"][0]["rows"]+rows:
        r.update(price_buy_pln_kwh=.59, forecast_pv_total_kwh=.01, forecast_load_kwh=.25)
    for r in rows:r.update(forecast_heat_pump_load_kwh=.15)
    calls=[]
    for i in range(12):
        inputs=dict(rows=copy.deepcopy(rows),initial_soc_pct=47,capacity_kwh=15,reserve_pct=15,
            eta_c=.9,eta_d=.95,degradation=.01,min_margin=.03,max_power_kw=5,
            slot_minutes=15,sale_floor_pct=[15]*192,terminal_soc_pct=47,soc_step_pct=.1,
            max_soc_pct=100,required_soc_pcts=[15]*192,battery_sales_enabled=False,
            allow_terminal_shortfall=False,max_grid_import_kw=12)
        flows=[dict(soc_start_pct=47,soc_end_pct=47,pv_kwh=.01,load_kwh=.4,pv_to_bat_kwh=0,
            grid_charge_kwh=0,grid_load_kwh=.39,battery_to_load_kwh=0,battery_sell_kwh=0,
            battery_discharge_internal_kwh=0,battery_charge_internal_kwh=0,
            pv_export_kwh=0,pv_curtail_kwh=0,slot_cost_pln=.39*.59) for r in rows]
        calls.append(dict(stage="SYNTHETIC_ATTEMPT",status="OK",optimizer_inputs=inputs,
                          optimizer_result=dict(flows=flows,objective_pln=round(192*.39*.59,6))))
    p["stages"]=p["stages"][:2]+calls
    payload=json.dumps(p).encode()
    start=time.perf_counter()
    for _ in range(4):
        result=audit_trace(payload,ATTEMPT,RUN)
        assert result==dict(outcome="CHECKS_PASSED",calls={"CHECKS_PASSED":12},reasons={},publication="LEGACY_UNBOUND",runtime="LEGACY_MISSING",flow_rows="LEGACY_MISSING",row_reasons=[]),result
    ms=(time.perf_counter()-start)*250
    report=dict(data="SYNTHETIC_ONLY",architecture=platform.machine(),payload_bytes=len(payload),
                horizon_slots=192,optimizer_calls=12,mean_audit_ms=round(ms,2),result=result)
    Path(args.output).write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report))
if __name__=="__main__":main()
