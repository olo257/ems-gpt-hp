-- MariaDB only. Run as DBA in ems_gpt after reviewing definer policy.
-- Views expose closed, canonical, unambiguous slots and only needed fields.
-- SQL SECURITY DEFINER: the DBA/managed definer must retain SELECT on sources,
-- the HP application never receives direct SELECT on Core telemetry or PPD.
-- Do not use OR REPLACE: an existing object requires separate review.
CREATE SQL SECURITY DEFINER VIEW IF NOT EXISTS ems_gpt_hp_settlement_slots_v1 AS
SELECT s.slot_id,s.slot_start_utc,s.slot_start_local,s.slot_end,s.actual_recorded_at,
       s.plan_run_id,s.plan_stage,s.plan_validation_status,s.plan_published_at,s.ppd_locked_at,
       s.price_source,s.price_buy_pln_kwh,s.price_sell_pln_kwh,
       s.soc_start_plan_pct,s.soc_end_plan_pct,s.planned_buy_kwh,s.planned_sell_kwh,
       s.planned_battery_charge_kwh,s.planned_battery_discharge_kwh,s.planned_pv_to_bat_kwh,
       s.planned_pv_export_kwh,s.planned_pv_to_cwu_kwh,s.planned_pv_to_ev_kwh,
       s.planned_pv_curtail_kwh,s.forecast_pv_total_kwh,s.forecast_load_kwh,
       s.forecast_heat_pump_load_kwh
FROM ems_gpt_slots s
JOIN ems_gpt_core_slot_calendar c ON c.slot_id=s.slot_id AND c.slot_start_utc=s.slot_start_utc
 AND c.slot_start_local=s.slot_start_local AND c.local_fold=0
WHERE s.actual_recorded_at IS NOT NULL AND s.slot_start=s.slot_start_local
 AND s.local_fold=0
 AND NOT EXISTS (SELECT 1 FROM ems_gpt_core_slot_calendar c2
   WHERE c2.slot_start_local=c.slot_start_local AND c2.slot_id<>c.slot_id);

CREATE SQL SECURITY DEFINER VIEW IF NOT EXISTS ems_gpt_hp_settlement_samples_v1 AS
SELECT s.slot_id,s.slot_start_utc,t.captured_at,t.grid_power_w,t.pv_power_w,t.load_power_w,
       t.battery_charge_power_w,t.battery_discharge_power_w,t.soc_pct,
       t.hp_heat_consumption_w,t.dhw_power_w,t.hp_cool_consumption_w,
       t.rce_buy_pln_kwh,t.rce_sell_pln_kwh
FROM ems_gpt_hp_settlement_slots_v1 s
JOIN ems_gpt_telemetry_snapshots t ON t.slot_start=s.slot_start_local
 AND t.slot_id=s.slot_id AND t.slot_start_utc=s.slot_start_utc
WHERE t.captured_at>=s.slot_start_local AND t.captured_at<s.slot_end;

CREATE SQL SECURITY DEFINER VIEW IF NOT EXISTS ems_gpt_hp_settlement_ppd_v1 AS
SELECT s.slot_id,s.slot_start_utc,d.process_name,d.plan_run_id,d.ppd_run_id,
       d.eligible,d.published_at,d.valid_until,m.status AS module_status,
       m.input_watermark AS module_plan_run_id,m.completed_at AS module_completed_at,
       e.planned_state,e.effective_state,e.observed_state,e.observed_energy_kwh,
       e.control_origin,e.recorded_at
FROM ems_gpt_hp_settlement_slots_v1 s
JOIN ems_gpt_core_process_decisions d ON d.slot_start=s.slot_start_local AND d.slot_id=s.slot_id
LEFT JOIN ems_gpt_core_module_runs m ON m.run_id=d.ppd_run_id AND m.module_name='ppd'
LEFT JOIN ems_gpt_core_process_execution e ON e.slot_start=d.slot_start AND e.slot_id=d.slot_id
 AND e.process_name=d.process_name AND e.command_id IS NULL;

CREATE TABLE IF NOT EXISTS ems_gpt_hp_core_settlement_v1 (
 slot_start_utc DATETIME(6) NOT NULL PRIMARY KEY,
 slot_id VARCHAR(32) NOT NULL UNIQUE,
 plan_run_id CHAR(36) NOT NULL,
 ppd_run_id CHAR(36) NOT NULL,
 attempt_id CHAR(36) NOT NULL,
 archived_at_utc DATETIME(6) NOT NULL,
 evidence_sha256 CHAR(64) NOT NULL,
 evidence_json LONGTEXT NOT NULL,
 INDEX ix_settlement_plan(plan_run_id),
 CHECK (JSON_VALID(evidence_json))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
