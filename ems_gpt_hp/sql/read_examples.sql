-- Optional read-only examples for analyst/DBA, not run by the daemon.
-- Run in ems_gpt. UTC join works even when core_slot_id was absent at capture.
SELECT hp.slot_start_utc, cal.slot_id, hp.mode, hp.sample_count,
       hp.co_electric_kwh, hp.co_thermal_kwh, hp.quality_status
FROM ems_gpt_hp_slot_15 hp
LEFT JOIN ems_gpt_core_slot_calendar cal ON cal.slot_start_utc=hp.slot_start_utc
ORDER BY hp.slot_start_utc DESC LIMIT 96;

SELECT local_day, expected_slots, observed_slots, complete_slots,
       co_electric_kwh, known_co_electric_kwh, co_thermal_kwh, cop
FROM ems_gpt_hp_daily ORDER BY local_day DESC LIMIT 40;
