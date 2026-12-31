-- DBA read-only diagnostics in ems_gpt; no grants, no repair, no mutations.
-- Use a fixed UTC range (example: local 31 Dec 2026 00:00–16:00 CET).
-- Query 1 groups ONLY closed source slots. It does not certify trace integrity.
WITH
bounds AS (
    SELECT CAST('2026-12-30 23:00:00' AS DATETIME) AS a,
           CAST('2026-12-31 15:00:00' AS DATETIME) AS b
),
slots AS (
    SELECT s.* FROM ems_gpt_hp_settlement_slots_v1 s CROSS JOIN bounds
    WHERE s.slot_start_utc>=a AND s.slot_start_utc<b
),
samples AS (
    SELECT m.slot_id, COUNT(*) AS n,
           COUNT(DISTINCT TIMESTAMPDIFF(MINUTE,s.slot_start_local,m.captured_at)) AS bins
    FROM slots s JOIN ems_gpt_hp_settlement_samples_v1 m ON m.slot_id=s.slot_id
    AND m.slot_start_utc=s.slot_start_utc
    GROUP BY m.slot_id
),
traces AS (
    SELECT t.run_id, COUNT(*) AS trace_count,
           MAX(JSON_UNQUOTE(JSON_EXTRACT(t.trace_json,'$.runtime_provenance.app_version'))) AS version
    FROM ems_gpt_planner_traces t JOIN (SELECT DISTINCT plan_run_id FROM slots) r
      ON t.run_id=r.plan_run_id
    WHERE t.status='PUBLISHED' GROUP BY t.run_id
)
SELECT DATE(s.slot_start_local) AS day,
       CASE WHEN t.trace_count=1 THEN COALESCE(t.version,'UNKNOWN')
            ELSE 'TRACE_MISSING_OR_AMBIGUOUS' END AS core_version,
       COUNT(*) AS source_slots, COUNT(a.slot_id) AS archived,
       SUM(a.slot_id IS NULL) AS missing,
       SUM(a.slot_id IS NULL AND COALESCE(m.n,0)<>15) AS missing_count_not_15,
       SUM(a.slot_id IS NULL AND COALESCE(m.n,0)=15 AND COALESCE(m.bins,0)<>15) AS missing_duplicate_bins,
       SUM(a.slot_id IS NULL AND COALESCE(m.n,0)=15 AND COALESCE(m.bins,0)=15) AS missing_full_minutes
FROM slots s LEFT JOIN ems_gpt_hp_core_settlement_v1 a ON a.slot_id=s.slot_id
LEFT JOIN samples m ON m.slot_id=s.slot_id
LEFT JOIN traces t ON t.run_id=s.plan_run_id
GROUP BY day,core_version ORDER BY day,core_version;

-- Query 2: compare mutable closed header vs exact published plan stage.
-- Differences are a triage signal, not the collector's authoritative
-- FORECAST_CHANGED count: that uses the verified, selected solver trace.
SELECT s.slot_start_local, s.plan_run_id,
       s.forecast_pv_total_kwh AS header_pv, p.forecast_pv_total_kwh AS plan_pv,
       s.forecast_load_kwh AS header_base, p.forecast_load_kwh AS plan_base,
       s.forecast_heat_pump_load_kwh AS header_hp, p.forecast_heat_pump_load_kwh AS plan_hp
FROM ems_gpt_hp_settlement_slots_v1 s
JOIN ems_gpt_plan_stage_rows p ON p.run_id=s.plan_run_id AND p.slot_start_utc=s.slot_start_utc
LEFT JOIN ems_gpt_hp_core_settlement_v1 a ON a.slot_id=s.slot_id
WHERE s.slot_start_utc >= '2026-12-30 23:00:00' AND s.slot_start_utc < '2026-12-31 15:00:00'
AND a.slot_id IS NULL AND (
   NOT (s.forecast_pv_total_kwh <=> p.forecast_pv_total_kwh)
   AND (s.forecast_pv_total_kwh IS NULL OR p.forecast_pv_total_kwh IS NULL
        OR ABS(s.forecast_pv_total_kwh-p.forecast_pv_total_kwh)>0.000002)
OR NOT (s.forecast_load_kwh <=> p.forecast_load_kwh)
   AND (s.forecast_load_kwh IS NULL OR p.forecast_load_kwh IS NULL
        OR ABS(s.forecast_load_kwh-p.forecast_load_kwh)>0.000002)
OR NOT (s.forecast_heat_pump_load_kwh <=> p.forecast_heat_pump_load_kwh)
   AND (s.forecast_heat_pump_load_kwh IS NULL OR p.forecast_heat_pump_load_kwh IS NULL
        OR ABS(s.forecast_heat_pump_load_kwh-p.forecast_heat_pump_load_kwh)>0.000002)
)
ORDER BY s.slot_start_utc LIMIT 672;
