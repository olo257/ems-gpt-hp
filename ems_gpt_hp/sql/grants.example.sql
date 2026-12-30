-- ADMIN ONLY, manually customize password AND restrict host to actual app
-- network/address where possible. Do not copy the password into Git.
-- This example deliberately uses a placeholder, do not execute unchanged.
-- No schema-wide privileges, no write access to existing EMS-GPT Core tables.
CREATE USER 'ems_gpt_hp_app'@'REPLACE_APP_HOST' IDENTIFIED BY 'REPLACE_STRONG_PASSWORD';
GRANT SELECT ON ems_gpt.ems_gpt_hp_schema TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT, UPDATE ON ems_gpt.ems_gpt_hp_samples TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT, UPDATE ON ems_gpt.ems_gpt_hp_slot_15 TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT, UPDATE ON ems_gpt.ems_gpt_hp_hourly TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT, UPDATE ON ems_gpt.ems_gpt_hp_daily TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_runs TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_models TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_forecast_batches TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_forecast_hourly TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_forecast_slots TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
-- Optional Core UTC calendar integration (read-only):
GRANT SELECT ON ems_gpt.ems_gpt_core_slot_calendar TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';

-- Optional after DBA applies history.sql (append-only historical recovery):
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_history_15 TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_history_hourly TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_history_15_recovery TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_history_hourly_recovery TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';

-- Optional 0.4.8 room-only history (after DBA applies room_history.sql).
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_room_history TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';

-- Optional 0.5.0 weather shadow, after DBA applies weather_shadow.sql.
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_weather_batches TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_weather_slots TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';

-- Optional 0.5.1 model shadow, after DBA applies shadow_forecasts.sql.
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_shadow_forecasts TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';

-- After DBA applies operation_power.sql (0.5.17):
GRANT SELECT, INSERT ON ems_gpt.ems_gpt_hp_operation_energy TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
