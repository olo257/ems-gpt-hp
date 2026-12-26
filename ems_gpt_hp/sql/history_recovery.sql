-- DBA only. Immutable Recorder recovery rows for UTC keys already occupied by
-- incomplete imports in history.sql. Runtime uses SELECT and INSERT only.
-- Apply after history.sql; never alters or deletes existing historical rows.
CREATE TABLE IF NOT EXISTS ems_gpt_hp_history_15_recovery (
 slot_start_utc DATETIME(6) PRIMARY KEY,
 outdoor DOUBLE NULL, inlet DOUBLE NULL, outlet DOUBLE NULL,
 flow DOUBLE NULL, freq DOUBLE NULL, heat DOUBLE NULL, electric DOUBLE NULL,
 dhw DOUBLE NULL, cool DOUBLE NULL, room DOUBLE NULL, rh DOUBLE NULL,
 garden DOUBLE NULL, pv DOUBLE NULL, wind DOUBLE NULL,
 signed_water_proxy_kw DOUBLE NULL, mode VARCHAR(16) NOT NULL,
 source VARCHAR(32) NOT NULL, imported_at_utc DATETIME(6) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_gpt_hp_history_hourly_recovery (
 hour_start_utc DATETIME(6) PRIMARY KEY,
 co_electric_kwh DOUBLE NULL, outdoor_c DOUBLE NULL, co_thermal_kwh DOUBLE NULL,
 supply_c DOUBLE NULL, dhw_electric_kwh DOUBLE NULL, cool_electric_kwh DOUBLE NULL,
 room_c DOUBLE NULL, source VARCHAR(32) NOT NULL, imported_at_utc DATETIME(6) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
