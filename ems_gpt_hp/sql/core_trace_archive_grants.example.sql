-- DBA only. Replace host with each existing EMS-GPT HP account host.
-- Do not create a new account or change its password. No SQL write on Core.
GRANT SELECT (attempt_id,run_id,created_at,status,trace_json) ON ems_gpt.ems_gpt_planner_traces TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_core_trace_archive TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
