-- EMS-GPT HP 0.4.3 - additive schema v2. Apply manually to the chosen EXISTING
-- database (default ems_gpt). Never run as an automatic Core migration.
-- UTC DATETIME keys. No FK or DDL against EMS-GPT Core tables.
CREATE TABLE IF NOT EXISTS ems_gpt_hp_schema (
  id TINYINT PRIMARY KEY,
  schema_version INT NOT NULL,
  installed_at_utc DATETIME(6) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_gpt_hp_samples (
  minute_start_utc DATETIME(6) PRIMARY KEY,
  captured_at_utc DATETIME(6) NOT NULL,
  outdoor DOUBLE NULL, inlet DOUBLE NULL, outlet DOUBLE NULL,
  flow DOUBLE NULL, freq DOUBLE NULL, heat DOUBLE NULL, electric DOUBLE NULL,
  dhw DOUBLE NULL, cool DOUBLE NULL, room DOUBLE NULL, rh DOUBLE NULL,
  garden DOUBLE NULL, pv DOUBLE NULL, wind DOUBLE NULL,
  defrosting_state VARCHAR(16) NOT NULL,
  threeway_valve_state VARCHAR(16) NOT NULL,
  twoway_valve_state VARCHAR(16) NOT NULL,
  internal_heater_state VARCHAR(16) NOT NULL,
  external_heater_state VARCHAR(16) NOT NULL,
  force_heater_state VARCHAR(16) NOT NULL,
  numeric_present TINYINT NOT NULL,
  quality_json LONGTEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_gpt_hp_slot_15 (
  slot_start_utc DATETIME(6) PRIMARY KEY,
  core_slot_id VARCHAR(32) NULL,
  sample_count TINYINT NOT NULL,
  expected_samples TINYINT NOT NULL DEFAULT 15,
  quality_status VARCHAR(24) NOT NULL,
  outdoor DOUBLE NULL, inlet DOUBLE NULL, outlet DOUBLE NULL,
  flow DOUBLE NULL, freq DOUBLE NULL, heat DOUBLE NULL, electric DOUBLE NULL,
  dhw DOUBLE NULL, cool DOUBLE NULL, room DOUBLE NULL, rh DOUBLE NULL,
  garden DOUBLE NULL, pv DOUBLE NULL, wind DOUBLE NULL,
  signed_water_proxy_kw DOUBLE NULL,
  mode VARCHAR(16) NOT NULL,
  co_electric_kwh DOUBLE NULL, co_thermal_kwh DOUBLE NULL,
  dhw_electric_kwh DOUBLE NULL, cool_electric_kwh DOUBLE NULL,
  defrost_sample_minutes TINYINT NULL,
  updated_at_utc DATETIME(6) NOT NULL,
  INDEX ix_hp_core_slot(core_slot_id),
  INDEX ix_hp_mode(mode,slot_start_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_gpt_hp_hourly (
  hour_start_utc DATETIME(6) PRIMARY KEY,
  expected_slots SMALLINT NOT NULL, observed_slots SMALLINT NOT NULL,
  complete_slots SMALLINT NOT NULL,
  co_electric_kwh DOUBLE NULL, co_thermal_kwh DOUBLE NULL,
  dhw_electric_kwh DOUBLE NULL, cool_electric_kwh DOUBLE NULL,
  known_co_electric_kwh DOUBLE NOT NULL, known_co_thermal_kwh DOUBLE NOT NULL,
  cop DOUBLE NULL, room_c DOUBLE NULL, outdoor_c DOUBLE NULL, supply_c DOUBLE NULL,
  defrost_sample_minutes SMALLINT NULL,
  updated_at_utc DATETIME(6) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_gpt_hp_daily (
  local_day DATE PRIMARY KEY,
  day_start_utc DATETIME(6) NOT NULL, day_end_utc DATETIME(6) NOT NULL,
  expected_slots SMALLINT NOT NULL, observed_slots SMALLINT NOT NULL,
  complete_slots SMALLINT NOT NULL,
  co_electric_kwh DOUBLE NULL, co_thermal_kwh DOUBLE NULL,
  dhw_electric_kwh DOUBLE NULL, cool_electric_kwh DOUBLE NULL,
  known_co_electric_kwh DOUBLE NOT NULL, known_co_thermal_kwh DOUBLE NOT NULL,
  cop DOUBLE NULL, room_c DOUBLE NULL, outdoor_c DOUBLE NULL, supply_c DOUBLE NULL,
  defrost_sample_minutes SMALLINT NULL,
  updated_at_utc DATETIME(6) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_gpt_hp_runs (
  run_id CHAR(36) PRIMARY KEY,
  started_at_utc DATETIME(6) NOT NULL, finished_at_utc DATETIME(6) NOT NULL,
  status VARCHAR(32) NOT NULL,
  history_start_utc DATETIME(6) NULL, history_end_utc DATETIME(6) NULL,
  training_slots INT NOT NULL,
  hybrid_status VARCHAR(32) NOT NULL, physical_status VARCHAR(32) NOT NULL,
  report_json LONGTEXT NOT NULL,
  INDEX ix_hp_run_time(finished_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_gpt_hp_models (
  model_id CHAR(36) PRIMARY KEY,
  run_id CHAR(36) NOT NULL,
  model_kind VARCHAR(32) NOT NULL,
  equipment_model VARCHAR(40) NOT NULL,
  trained_until_utc DATETIME(6) NOT NULL, validated_through_utc DATETIME(6) NOT NULL,
  created_at_utc DATETIME(6) NOT NULL,
  status VARCHAR(32) NOT NULL,
  model_json LONGTEXT NOT NULL,
  INDEX ix_hp_model_kind(model_kind,created_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_gpt_hp_forecast_batches (
  forecast_id CHAR(36) PRIMARY KEY,
  issued_at_utc DATETIME(6) NOT NULL,
  model_kind VARCHAR(32) NOT NULL,
  source VARCHAR(60) NOT NULL,
  status VARCHAR(32) NOT NULL,
  training_examples INT NOT NULL,
  horizon_hours SMALLINT NOT NULL,
  INDEX ix_hp_forecast_issued(issued_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Retained for history compatibility. New forecasts use quarter-hour slots.
CREATE TABLE IF NOT EXISTS ems_gpt_hp_forecast_hourly (
  forecast_id CHAR(36) NOT NULL,
  hour_start_utc DATETIME(6) NOT NULL,
  candidate_kwh DOUBLE NULL, core_hourly_proxy_kwh DOUBLE NULL,
  persistence_kwh DOUBLE NULL,
  PRIMARY KEY(forecast_id,hour_start_utc),
  INDEX ix_hp_forecast_hour(hour_start_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_gpt_hp_forecast_slots (
  forecast_id CHAR(36) NOT NULL,
  slot_start_utc DATETIME(6) NOT NULL,
  candidate_kwh DOUBLE NULL, core_proxy_kwh DOUBLE NULL,
  persistence_kwh DOUBLE NULL,
  PRIMARY KEY(forecast_id,slot_start_utc),
  INDEX ix_hp_forecast_slot(slot_start_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Marker last: the runtime refuses missing/incompatible schema.
INSERT IGNORE INTO ems_gpt_hp_schema(id,schema_version,installed_at_utc)
VALUES(1,2,UTC_TIMESTAMP(6));
UPDATE ems_gpt_hp_schema SET schema_version=2 WHERE id=1 AND schema_version=1;
