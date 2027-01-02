-- DBA: after deploying Core 0.41.9, grant SELECT to the existing HP account.
-- Replace host with the exact existing account host, not a new account or wildcard.
-- No INSERT, UPDATE, DELETE, DDL, or schema-wide grant is required.
GRANT SELECT ON ems_gpt.ems_gpt_core_temperature_15 TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';

-- 0.5.49: Core owns the append-only configuration registry.
GRANT SELECT ON ems_gpt.ems_gpt_core_temperature_source_history TO 'ems_gpt_hp_app'@'REPLACE_APP_HOST';
