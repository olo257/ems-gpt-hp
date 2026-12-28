-- Optional 0.5.1. DBA applies manually. No writes to any existing table.
CREATE TABLE IF NOT EXISTS ems_gpt_hp_shadow_forecasts (
 forecast_id CHAR(36) NOT NULL PRIMARY KEY,
 origin_utc DATETIME(6) NOT NULL,
 decision_at_utc DATETIME(6) NOT NULL,
 finished_at_utc DATETIME(6) NOT NULL,
 site_key CHAR(64) NOT NULL,
 weather_snapshot_id CHAR(64) NULL,
 status VARCHAR(32) NOT NULL,
 reason VARCHAR(64) NULL,
 payload_sha256 CHAR(64) NOT NULL,
 payload_json MEDIUMTEXT NOT NULL,
 INDEX ix_hp_shadow_site_origin(site_key,origin_utc),
 CHECK (decision_at_utc >= origin_utc AND finished_at_utc >= decision_at_utc),
 CHECK (finished_at_utc < DATE_ADD(origin_utc, INTERVAL 15 MINUTE))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
