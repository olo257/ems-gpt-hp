-- Only if the existing HP DB account is missing these column-level reads.
-- Substitute the existing account host; do not create a new account.
GRANT SELECT (run_id,published_at,status,validation_status,expected_slots) ON ems_gpt.ems_gpt_plan_runs TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT (run_id,slot_start_utc,forecast_heat_pump_load_kwh) ON ems_gpt.ems_gpt_plan_stage_rows TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT (event_type,created_at,payload_json) ON ems_gpt.ems_gpt_core_events TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
