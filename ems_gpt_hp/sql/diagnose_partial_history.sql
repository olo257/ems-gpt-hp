-- Read-only phpMyAdmin diagnostics for Recorder history coverage.
-- These queries do not modify any table.

-- Confirm primary keys before interpreting duplicate-key behavior.
SELECT TABLE_NAME, COLUMN_NAME, COLUMN_KEY
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('ems_gpt_hp_history_15', 'ems_gpt_hp_history_hourly')
  AND COLUMN_KEY = 'PRI'
ORDER BY TABLE_NAME, ORDINAL_POSITION;

-- Forty-day quarter rows that cannot satisfy the HP recovery completeness gate.
SELECT source, COUNT(*) AS rows_total,
       SUM(outdoor IS NOT NULL AND inlet IS NOT NULL AND outlet IS NOT NULL
           AND flow IS NOT NULL AND freq IS NOT NULL AND heat IS NOT NULL
           AND electric IS NOT NULL AND dhw IS NOT NULL AND cool IS NOT NULL
           AND mode <> 'UNKNOWN') AS rows_hp_complete,
       SUM(outdoor IS NULL OR inlet IS NULL OR outlet IS NULL
           OR flow IS NULL OR freq IS NULL OR heat IS NULL
           OR electric IS NULL OR dhw IS NULL OR cool IS NULL
           OR mode = 'UNKNOWN') AS rows_hp_incomplete
FROM ems_gpt_hp_history_15
WHERE slot_start_utc >= UTC_TIMESTAMP() - INTERVAL 40 DAY
  AND slot_start_utc < UTC_TIMESTAMP()
GROUP BY source
ORDER BY source;

-- Forty-day hourly rows that fail the required electricity/outdoor gate.
SELECT source, COUNT(*) AS rows_total,
       SUM(co_electric_kwh IS NOT NULL AND outdoor_c IS NOT NULL) AS rows_recovery_usable,
       SUM(co_electric_kwh IS NULL OR outdoor_c IS NULL) AS rows_recovery_incomplete
FROM ems_gpt_hp_history_hourly
WHERE hour_start_utc >= UTC_TIMESTAMP() - INTERVAL 40 DAY
  AND hour_start_utc < UTC_TIMESTAMP()
GROUP BY source
ORDER BY source;
