# Open-Meteo live shadow archive — EMS-GPT HP 0.5.0

The archive is independent of the existing minute collector, SQL writer,
Recorder recovery, learning and six-hour CO forecast. No weather value enters
model A, Core, schedules, or actuation. B/C/D remain research-only.

## DBA installation (before starting 0.5.0)

In the existing `ems_gpt` MariaDB, execute `ems_gpt_hp/sql/weather_shadow.sql`
as administrator. Grant **only SELECT, INSERT** on `ems_gpt_hp_weather_batches`
and `ems_gpt_hp_weather_slots` to each already-existing host identity used by
`ems_gpt_hp_app`. Use `SHOW GRANTS` for each identity before and after. No
schema-wide privilege, UPDATE, DELETE, ALTER or CREATE for the app. Do not
change other tables, create new accounts or execute the entire example grants
file on an existing installation. Both tables are InnoDB. The app does not
perform DDL or modify earlier snapshots. Privileged DBA access is not limited
by application permissions; no automatic deletion/retention is enabled.

## Source and timestamps

- Open-Meteo live Forecast API, explicit DWD ICON-EU (`models=icon_eu`),
  4 days UTC hourly; 3h retrieval interval (configurable 1–6h). Default
  coordinates 52.23, 21.01 are a public Warsaw reference, not a home address.
  Options: `weather_shadow_enabled`, `weather_latitude`, `weather_longitude`,
  `weather_interval_hours`. Coordinates are sent to the provider; configure
  the expected grid deliberately. Public endpoint for eligible noncommercial use.
- Temperature °C, RH %, global horizontal shortwave W/m², wind m/s. Archive
  exactly the received UTF-8 bytes with SHA-256, request parameters, locally
  measured request/complete receipt UTC and SQL archive time. The stitched
  live forecast does not report a reliable model issue or run time; both
  columns are NULL. `generationtime_ms` is not forecast publication time.
- First slot is the first UTC quarter at or after complete receipt. 240 future
  quarters = 60h, end exclusive. Instantaneous variables interpolate within
  the forecast from hour to hour. Radiation is the preceding-hour mean: the
  following hourly endpoint supplies each quarter of that hour, preserving
  the source hourly mean. No zero filling; reject invalid units, timestamps,
  nulls in the used grid, truncated horizon, nonfinite/out-of-range values.
- `snapshot_id` hashes request site key, request/receipt timestamps, original
  payload checksum and normalization version. Repeated retrievals are distinct
  vintages even if weather is identical. Exact retry is idempotent. Batch and
  all 240 slots commit atomically. No retrospective synthetic forecasts.
- Select virtual forecast origin via `WeatherStore.select_as_of`: latest
  received <= origin, <= 12h old, one 48h continuous grid, same site/model.
  Receipt is actual acquisition, not inferred upstream issue. No cross-vintage
  stitching. This method is not called by CO or Core. Real model integration
  must explicitly support uncertain upstream issue time as a separate type.
- A single temporary handoff file `/data/weather-shadow-pending.json` preserves
  an acquired response across MariaDB failure/restart; clears after successful
  transaction. No SQLite or second archive. A database outage before retrieval,
  invalid provider response, or unavailable local storage can leave real gaps;
  never reconstruct them from observations or later forecast responses.
- Status UI under Prognoza, `/api/status` `weather_shadow`, complete snapshot
  export `GET /api/weather/snapshot?id=<sha256>` (base64 raw original, metadata,
  normalized slots). HA ingress only; all mutating HTTP methods rejected.

At default 8 vintages/day: ~320 vintages, 76,800 quarter forecasts in 40 days;
~2,920 vintages and 700,800 slots per year. Monitor space with SQL below and
reassess retention after 90 days; exact DB footprint depends on InnoDB pages,
indexes and payload lengths. No pruning by the app. Do not infer forecast
accuracy from collection success. Require at least 40 days with mature labels
and evaluate period-specific errors/coverage on real issue origins before
changing HP/Core logic. Last 48h of forecasts have incomplete future labels.

```sql
SELECT COUNT(*) AS vintages, MIN(received_at_utc) AS first_received,
       MAX(received_at_utc) AS last_received, SUM(slot_count) AS expected_slots,
       SUM(OCTET_LENGTH(raw_response)) AS raw_bytes
FROM ems_gpt_hp_weather_batches;
SELECT b.snapshot_id, b.received_at_utc, b.slot_count, COUNT(s.slot_start_utc) AS actual_slots
FROM ems_gpt_hp_weather_batches b LEFT JOIN ems_gpt_hp_weather_slots s USING(snapshot_id)
GROUP BY b.snapshot_id,b.received_at_utc,b.slot_count
HAVING actual_slots <> b.slot_count;
SELECT table_name, data_length+index_length AS bytes
FROM information_schema.tables WHERE table_schema=DATABASE()
AND table_name IN ('ems_gpt_hp_weather_batches','ems_gpt_hp_weather_slots');
```

Source: https://open-meteo.com/en/docs and https://open-meteo.com/en/docs/dwd-api.
