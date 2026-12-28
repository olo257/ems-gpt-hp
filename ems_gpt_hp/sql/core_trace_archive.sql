-- Optional 0.5.4. Apply manually in ems_gpt before enabling the collector.
-- Source created_at is copied verbatim, not interpreted as UTC.
CREATE TABLE IF NOT EXISTS ems_gpt_hp_core_trace_archive (
 attempt_id CHAR(36) NOT NULL PRIMARY KEY,
 run_id VARCHAR(36) NULL,
 source_created_at DATETIME(6) NOT NULL,
 archived_at_utc DATETIME(6) NOT NULL,
 source_schema_version SMALLINT UNSIGNED NULL,
 archive_contract VARCHAR(32) NOT NULL,
 trace_quality VARCHAR(32) NOT NULL,
 reason VARCHAR(64) NULL,
 first_slot_utc DATETIME(6) NULL,
 last_slot_utc DATETIME(6) NULL,
 slot_count SMALLINT UNSIGNED NULL,
 optimizer_evidence BOOLEAN NOT NULL,
 raw_bytes INT UNSIGNED NOT NULL,
 compressed_bytes INT UNSIGNED NOT NULL,
 raw_sha256 CHAR(64) NOT NULL,
 trace_gzip LONGBLOB NOT NULL,
 INDEX ix_hp_core_trace_archived(archived_at_utc),
 INDEX ix_hp_core_trace_run(run_id),
 CHECK (raw_bytes BETWEEN 1 AND 8388608),
 CHECK (compressed_bytes > 0),
 CHECK (slot_count IS NULL OR slot_count BETWEEN 1 AND 288)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
