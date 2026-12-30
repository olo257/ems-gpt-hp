-- Existing exact account/host only. No Core writes, DDL, UPDATE or DELETE.
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_thermal_radiation_15 TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_thermal_runs TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
