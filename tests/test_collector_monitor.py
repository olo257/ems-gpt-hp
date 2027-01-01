from datetime import datetime, timedelta, timezone
from unittest import TestCase
from ems_gpt_hp.collector_monitor import snapshot

AT=datetime(2027,1,1,0,10,tzinfo=timezone.utc)
Q=timedelta(minutes=15)
END=datetime(2026,12,31,23,45,tzinfo=timezone.utc)


class MonitorTests(TestCase):
    def rows(self,s,**kwargs):
        result=snapshot(AT,s,**kwargs)
        self.assertFalse(result["actuation"])
        self.assertEqual(len(result["rows"]),len({r["id"] for r in result["rows"]}))
        return {r["id"]:r for r in result["rows"]}

    def test_writer_timestamp_bound_to_real_minute_not_gap_watermark(self):
        minute=AT-timedelta(minutes=1)
        s=dict(writer="IDLE",collector="COLLECTING",last_written_minute_utc=minute,last_written_utc=minute+timedelta(seconds=2),
               finalized_minute_utc=AT,continuity=dict(written_minutes=60,expected_minutes=60),
               outbox=dict(pending_minutes=0),last_poll_utc=AT)
        row=self.rows(s)["sql"]
        self.assertEqual(row["delay_seconds"],2)
        self.assertEqual(row["pending"],0)
        self.assertEqual(row["health"],"OK")
        s["last_written_minute_utc"]=None
        self.assertIsNone(self.rows(s)["sql"]["delay_seconds"])

    def test_unknown_disabled_stale_and_retries(self):
        r=self.rows(dict(collector="COLLECTING",last_poll_utc=AT-timedelta(minutes=4),
                         writer="RETRYING",writer_error_code="SQL_WRITE_FAILED",
                         weather_shadow={"state":"DISABLED"},core_economic_replay={"state":"UNAVAILABLE","reason":"UNSUPPORTED_RUNTIME"}))
        self.assertEqual(r["poll"]["health"],"WARNING")
        self.assertEqual(r["sql"]["health"],"ERROR")
        self.assertEqual(r["weather"]["health"],"DISABLED")
        self.assertEqual(r["replay"]["health"],"DISABLED")
        self.assertIsNone(r["temp_room"]["available"])
        self.assertEqual(r["thermal"]["health"],"UNKNOWN")

    def test_latest_slot_commit_and_historical_defrost_gap(self):
        co={END-Q:dict(co_electric_kwh=0,co_electric_kwh_recorded_at=END+timedelta(seconds=5),
                       defrost_gap_reason="INCOMPLETE_LIVE"),
            END-2*Q:dict(defrost_minutes=0,defrost_minutes_recorded_at=END-Q),
            END-3*Q:dict(defrost_gap_reason="RECOVERED_ENERGY_ONLY")}
        op={END-Q:dict(dhw_electric_kwh=0,dhw_electric_kwh_recorded_at=END+Q)}
        data=snapshot(AT,{},actuals=(co,op,{"co":"OK","operation":"OK"}),energy_end=END)
        rows={r["id"]:r for r in data["rows"]}
        self.assertEqual(rows["co_electric_kwh"]["available"],1)
        self.assertEqual(rows["co_electric_kwh"]["delay_seconds"],5)
        self.assertEqual(rows["dhw_electric_kwh"]["delay_seconds"],900)
        self.assertEqual(rows["defrost_minutes"]["available"],1)
        gaps={r["slot_start_utc"]:r["reason"] for r in data["defrost_gaps"]}
        self.assertEqual(gaps[END-Q],"INCOMPLETE_LIVE")
        self.assertEqual(gaps[END-3*Q],"RECOVERED_ENERGY_ONLY")
        self.assertEqual(len(gaps),95)
        self.assertNotIn(END-2*Q,gaps)
        data=snapshot(AT,{},actuals=({},{},{"co":"UNAVAILABLE"}),energy_end=END)
        self.assertEqual(data["defrost_gaps"],[])

    def test_weather_garage_and_settlement_verified_write_delays(self):
        t=END-Q
        s={"weather_shadow":{"state":"IDLE","interval_hours":3,"latest":{"received_at_utc":t,"archived_at_utc":t+timedelta(seconds=.1)}},
           "garage_thermal":{"state":"COLLECTING","checked_at_utc":AT,"expected_quarters":8,"temperature_quarters":8,
                             "latest_values":{"temperature":{"slot_start_utc":t,"recorded_at_utc":END+timedelta(minutes=5)}}},
           "core_settlement":{"state":"SCANNING","checked_at_utc":AT,"latest":{"slot_start_utc":t,"archived_at_utc":END+timedelta(minutes=5)},
                              "coverage_168h":{"archived_slots":240,"expected_slots":672,"pending_slots":367,"rejected_slots":65}}}
        r=self.rows(s)
        self.assertAlmostEqual(r["weather"]["delay_seconds"],.1)
        self.assertEqual(r["garage_temperature"]["delay_seconds"],300)
        self.assertEqual(r["settlement"]["delay_seconds"],300)
        self.assertEqual(r["settlement"]["pending"],367)
        self.assertEqual(r["settlement"]["health"],"WARNING")

    def test_history_does_not_mask_stale_check(self):
        state=dict(core_minute_coverage=dict(state="OK",checked_at_utc=AT,written_minutes=1414,expected_minutes=1440))
        self.assertEqual(self.rows(state)["core_minute"]["category"],"HISTORY")
        state["core_minute_coverage"]["checked_at_utc"]=AT-timedelta(minutes=4)
        self.assertEqual(self.rows(state)["core_minute"]["category"],"CURRENT")

    def test_audit_progress_distinct_from_violation_and_integrity(self):
        a=dict(state="SCANNING",checked_at_utc=AT,checked=144,expected=410,latest={"outcome":"CHECKS_PASSED"})
        self.assertEqual(self.rows({"core_trace_audit":a})["audit"]["category"],"PROGRESS")
        a["outcomes"]={"VIOLATION":1}
        self.assertEqual(self.rows({"core_trace_audit":a})["audit"]["category"],"CURRENT")
        a["outcomes"]={"INTEGRITY_ERROR":1}
        self.assertEqual(self.rows({"core_trace_audit":a})["audit"]["health"],"ERROR")

    def test_research_and_strict_coverage_never_combined(self):
        s=dict(core_settlement={"state":"IDLE","checked_at_utc":AT,"coverage_168h":{"archived_slots":288,"expected_slots":672}},
               core_recorder_research_coverage={"state":"OK","checked_at_utc":AT,"coverage_7d":{"original_complete_quarters":525,"shadow_completed_quarters":74,"research_complete_quarters":599,"expected_quarters":672}},
               model_shadow={"state":"IDLE","checked_at_utc":AT,"latest":{"status":"UNAVAILABLE","reason":"INSUFFICIENT_ARCHIVED_ISSUES"}})
        r=snapshot(AT,s)
        self.assertEqual(r["settlement_coverage"]["strict"]["available"],288)
        self.assertEqual(r["settlement_coverage"]["research"]["research_complete_quarters"],599)
        self.assertEqual(self.rows(s)["shadow"]["category"],"RESEARCH")
