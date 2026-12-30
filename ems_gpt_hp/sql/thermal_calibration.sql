-- DBA only. Separate optional archive and immutable research results.
CREATE TABLE IF NOT EXISTS ems_gpt_hp_thermal_radiation_15 (
  site_key CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  slot_start_utc DATETIME(6) NOT NULL,
  irradiance_w_m2 DOUBLE NOT NULL,
  native_seconds SMALLINT UNSIGNED NOT NULL,
  raw_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  received_at_utc DATETIME(6) NOT NULL,
  source VARCHAR(48) NOT NULL,
  PRIMARY KEY (site_key, slot_start_utc),
  CHECK (irradiance_w_m2 BETWEEN 0 AND 1600),
  CHECK (native_seconds IN (600,900,1800,3600)),
  CHECK (MOD(MINUTE(slot_start_utc),15)=0 AND SECOND(slot_start_utc)=0 AND MICROSECOND(slot_start_utc)=0),
  CHECK (slot_start_utc + INTERVAL 15 MINUTE <= received_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE IF NOT EXISTS ems_gpt_hp_thermal_runs (
  run_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
  site_key CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  contract VARCHAR(48) NOT NULL,
  finished_at_utc DATETIME(6) NOT NULL,
  accepted BOOLEAN NOT NULL,
  report_json LONGTEXT NOT NULL,
  report_sha256 CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  KEY thermal_latest (site_key, contract, finished_at_utc),
  KEY thermal_accepted (site_key, contract, accepted, finished_at_utc),
  CHECK (accepted IN (0,1)), CHECK (JSON_VALID(report_json))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
