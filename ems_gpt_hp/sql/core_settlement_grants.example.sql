-- Apply only after DBA approval, once for each existing HP host identity.
-- No SELECT on underlying Core tables, UPDATE, DELETE, CREATE or DROP.
GRANT SELECT ON ems_gpt.ems_gpt_hp_settlement_slots_v1 TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT ON ems_gpt.ems_gpt_hp_settlement_samples_v1 TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT ON ems_gpt.ems_gpt_hp_settlement_ppd_v1 TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_core_settlement_v1 TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';


-- Core Recorder economic estimates: read-only four projected columns, no raw telemetry.
GRANT SELECT (minute_start_utc, source, recovered_at_utc, evidence_json) ON ems_gpt.ems_gpt_core_recorder_minute_shadow TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
