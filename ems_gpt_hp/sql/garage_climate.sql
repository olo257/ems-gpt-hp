-- DBA only; one immutable value per sensor role / UTC quarter / installation scope.
CREATE TABLE IF NOT EXISTS ems_gpt_hp_garage_climate_15 (
 scope_id CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
 slot_start_utc DATETIME(6) NOT NULL,
 channel VARCHAR(16) NOT NULL,
 entity_id VARCHAR(128) NOT NULL,
 value_num DOUBLE NOT NULL,
 recorded_at_utc DATETIME(6) NOT NULL,
 source VARCHAR(48) NOT NULL,
 PRIMARY KEY (scope_id,slot_start_utc,channel),
 CHECK (channel IN ('temperature','humidity')),
 CHECK ((channel='temperature' AND value_num BETWEEN -30 AND 55) OR (channel='humidity' AND value_num BETWEEN 0 AND 100)),
 CHECK (MOD(MINUTE(slot_start_utc),15)=0 AND SECOND(slot_start_utc)=0 AND MICROSECOND(slot_start_utc)=0),
 CHECK (slot_start_utc + INTERVAL 15 MINUTE <= recorded_at_utc),
 CHECK (source='HA_RECORDER_5MIN_X3_V1')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
