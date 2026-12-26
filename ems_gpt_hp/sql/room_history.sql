-- Optional 0.4.8 additive migration: temperature-only Recorder history.
-- DBA applies manually, no UPDATE/DELETE grants, no changes to original rows.
CREATE TABLE IF NOT EXISTS ems_gpt_hp_room_history (
 entity_id VARCHAR(255) NOT NULL,
 period_minutes SMALLINT UNSIGNED NOT NULL,
 period_start_utc DATETIME(6) NOT NULL,
 room_c DOUBLE NOT NULL,
 source VARCHAR(32) NOT NULL,
 imported_at_utc DATETIME(6) NOT NULL,
 PRIMARY KEY (entity_id,period_minutes,period_start_utc),
 CHECK (period_minutes IN (15,60)),
 CHECK (room_c BETWEEN -5 AND 55)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
