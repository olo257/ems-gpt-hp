"""Synthetic Core trace compression/inspection workload, no HASS/SQL/real data."""
import argparse
import copy
from datetime import datetime, timedelta, timezone
import json
import platform
import resource
from statistics import median
import time
from pathlib import Path
from ems_gpt_hp.core_replay_archive import ArchiveEntry, MAX_RAW_BYTES

START=datetime(2026,10,25,0,tzinfo=timezone.utc)
ATTEMPT="62f2b241-8149-48b6-9a7f-d0c5d5e52fcc"
RUN="ca37cc9d-0690-4a0b-9eb3-a22069c93c48"


def source(n,passes):
    rows=[]
    for i in range(n):
        t=START+i*timedelta(minutes=15)
        rows.append(dict(slot_start_utc=t.replace(tzinfo=None).isoformat(),
                         slot_start=t.isoformat(),price_source="PSE_API",
                         price_buy_pln_kwh=.59+(.01*((i*19)%53)),
                         price_sell_pln_kwh=.01*((i*19)%53),
                         forecast_pv_total_kwh=round(max(0,(i%96-24)*(72-i%96)/2400),5),
                         forecast_load_kwh=round(.18+.001*((i*19)%53),5),
                         buy_window=i%12<4,sale_window=i%12==8,
                         # Synthetic extra fields emulate repeated stage row structures.
                         **{f"synthetic_field_{j}":round((i*j%81)/100,4) for j in range(32)}))
    hp=[dict(r,forecast_heat_pump_load_kwh=.12+(i%17)/100) for i,r in enumerate(rows)]
    stages=[dict(stage="INPUTS",status="OK",rows=rows,initial_soc_pct=47,
        parameters=dict(battery_capacity_kwh=15,battery_min_soc_pct=15,
             battery_charge_efficiency=.9,battery_discharge_efficiency=.95,
             battery_max_power_kw=5,grid_import_limit_kw=12)),
             dict(stage="HP_ENERGY_INPUT",status="OK",rows=hp)]
    for j in range(passes):
        stages.append(dict(stage=f"OPTIMIZER_{j}",status="OK",
            optimizer_inputs=dict(rows=hp,initial_soc_pct=47),
            optimizer_result=dict(flows=[dict(soc_end_pct=round(47+i/20+j/10,3),
              pv_to_bat_kwh=0,grid_charge_kwh=.1,grid_load_kwh=.2,battery_sell_kwh=0)
              for i in range(n)])))
    return dict(schema_version=1,attempt_id=ATTEMPT,run_id=RUN,status="PUBLISHED",
       started_at="2026-10-25T02:00:00",complete=True,missing_stages=[],stages=stages)


def benchmark():
    result=[]
    for n,passes in ((48,2),(96,5),(192,10),(192,20)):
        p=source(n,passes)
        raw=json.dumps(p,ensure_ascii=False).encode()
        assert len(raw) <= MAX_RAW_BYTES
        row=dict(attempt_id=ATTEMPT,run_id=RUN,status="PUBLISHED",created_at=START.replace(tzinfo=None),
                 trace_json=raw,payload_bytes=len(raw))
        creation,verification=[],[]
        for _ in range(3):
            t=time.perf_counter();e=ArchiveEntry.from_row(row,START);creation.append((time.perf_counter()-t)*1000)
            t=time.perf_counter();assert e.verified_raw()==raw;verification.append((time.perf_counter()-t)*1000)
            assert e.report["trace_quality"]=="INPUT_EVIDENCE_PRESENT"
            assert e.report["full_replay_status"]=="NOT_VALIDATED"
        result.append(dict(slots=n,optimizer_passes=passes,raw_bytes=len(raw),
            compressed_bytes=len(e.compressed),compressed_pct=100*len(e.compressed)/len(raw),
            archive_cpu_wall_ms=median(creation),verify_wall_ms=median(verification)))
    return dict(data_origin="SYNTHETIC_ONLY",architecture=platform.machine(),
                source_build_known=False,actuation=False,scope="CPU_AND_COMPRESSION_NOT_DB_OR_ECONOMICS",
                process_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                workloads=result)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--expect-arch")
    parser.add_argument("--output",required=True)
    args=parser.parse_args()
    if args.expect_arch and platform.machine()!=args.expect_arch:raise SystemExit("architecture mismatch")
    result=benchmark()
    Path(args.output).write_text(json.dumps(result,indent=2)+"\n")
    for row in result["workloads"]:
        print(row["slots"],row["optimizer_passes"],"passes",row["raw_bytes"],"->",row["compressed_bytes"],
              f'{row["archive_cpu_wall_ms"]:.1f} ms')


if __name__=="__main__":main()
