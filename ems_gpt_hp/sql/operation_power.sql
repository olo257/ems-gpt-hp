-- DBA: additive table, no changes to existing history or privileges.
CREATE TABLE IF NOT EXISTS ems_gpt_hp_operation_energy (
  entity_id VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  period_minutes SMALLINT UNSIGNED NOT NULL,
  period_start_utc DATETIME(6) NOT NULL,
  energy_kwh DOUBLE NOT NULL,
  source VARCHAR(40) NOT NULL,
  recorded_at_utc DATETIME(6) NOT NULL,
  PRIMARY KEY (entity_id,period_minutes,period_start_utc),
  KEY ix_operation_period (period_minutes,period_start_utc),
  CHECK (period_minutes IN (15,60)),
  CHECK (energy_kwh >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- Grant SELECT, INSERT ON ems_gpt.ems_gpt_hp_operation_energy
-- to the existing dedicated HP runtime account (no UPDATE/DELETE/DDL).
