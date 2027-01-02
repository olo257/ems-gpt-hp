from datetime import datetime, timedelta, timezone
import unittest
from zoneinfo import ZoneInfo
from ems_gpt_hp.core_settlement import minute_source_coverage, research_minute_coverage, minute_source_counts
from ems_gpt_hp.collector_monitor import snapshot

UTC=timezone.utc
ZONE=ZoneInfo("Europe/Warsaw")
START=datetime(2027,1,1,0,0,tzinfo=UTC)

def row(q,m):
    return dict(slot_start_utc=q.replace(tzinfo=None),
                captured_at=q.astimezone(ZONE).replace(tzinfo=None)+timedelta(minutes=m,seconds=3))

class CoreMinuteCoverageTests(unittest.TestCase):
    def test_duplicates_cannot_mask_missing_minutes(self):
        rows=[row(START,m) for m in range(15) if m!=4]+[row(START,7),row(START,16)]
        result=minute_source_coverage(rows,START,START+timedelta(minutes=15),ZONE)
        self.assertEqual(result["written_minutes"],14)
        self.assertEqual(result["missing_minute_utc"],[START+timedelta(minutes=4)])
        self.assertEqual(result["duplicate_minutes"],1)
        self.assertEqual(result["invalid_rows"],1)

    def test_fall_back_utc_distinction(self):
        start=datetime(2027,10,31,0,0,tzinfo=UTC)
        rows=[row(start+timedelta(minutes=15*q),m) for q in range(8) for m in range(15)]
        result=minute_source_coverage(rows,start,start+timedelta(hours=2),ZONE)
        self.assertEqual(result["written_minutes"],120)
        self.assertEqual(result["missing_minutes"],0)

    def test_monitor_reports_core_source_separately(self):
        at=START+timedelta(minutes=15)
        result=minute_source_coverage([row(START,0)],START,at,ZONE)
        report=snapshot(at,dict(core_minute_coverage=dict(result,state="OK",checked_at_utc=at)))
        # lookup irrespective of other collector counts
        rows=report["rows"] if isinstance(report,dict) else report
        core=next(r for r in rows if r["id"]=="core_minute")
        self.assertEqual(core["health"],"WARNING")
        self.assertEqual(core["available"],1)
        self.assertEqual(core["expected"],15)
        self.assertIsNone(core["last_write_utc"])

    def test_unavailable_not_zero(self):
        report=snapshot(START,dict(core_minute_coverage=dict(state="UNAVAILABLE",checked_at_utc=START,error="READ_ERROR")))
        rows=report["rows"] if isinstance(report,dict) else report
        core=next(r for r in rows if r["id"]=="core_minute")
        self.assertEqual(core["health"],"ERROR")
        self.assertIsNone(core["available"])

    def test_recovered_quarter_is_not_live_and_duplicates_are_not_resolved(self):
        counts={START+timedelta(minutes=i):1 for i in range(45)}
        missing=START+timedelta(minutes=17);del counts[missing]
        duplicate=START+timedelta(minutes=30);counts[duplicate]=2
        shadow={missing,duplicate,START}
        end=START+timedelta(minutes=45)
        r=research_minute_coverage(counts,shadow,START,end)
        self.assertEqual(r["original_complete_quarters"],1)
        self.assertEqual(r["shadow_completed_quarters"],1)
        self.assertEqual(r["research_complete_quarters"],2)
        self.assertEqual(r["recovered_minutes"],1)
        self.assertEqual(r["unresolved_quarters"],1)
        self.assertEqual(r["duplicate_minutes"],1)
        self.assertFalse(r["eligible_for_live_settlement"])
        rows=snapshot(end,{"core_recorder_research_coverage":{"state":"OK","checked_at_utc":end,"coverage_24h":r}})["rows"]
        v=next(x for x in rows if x["id"]=="core_recorder_coverage_24h")
        self.assertEqual(v["available"],2)
        self.assertEqual(v["expected"],3)
        self.assertEqual(v["health"],"WARNING")

    def test_week_boundary_counts_exactly_672_utc_quarters(self):
        end=START+timedelta(days=7)
        counts={START+timedelta(minutes=i):1 for i in range(10080)}
        r=research_minute_coverage(counts,{end},START,end)
        self.assertEqual(r["expected_quarters"],672)
        self.assertEqual(r["research_complete_quarters"],672)
        self.assertEqual(r["recovered_minutes"],0)

    def test_unavailable_shadow_does_not_change_live_coverage(self):
        result=snapshot(START,{"core_recorder_research_coverage":{"state":"UNAVAILABLE","checked_at_utc":START,"error":"SQL"},
                              "core_minute_coverage":{"state":"OK","checked_at_utc":START,"written_minutes":1440,"expected_minutes":1440}})
        rows={r["id"]:r for r in result["rows"]}
        self.assertEqual(rows["core_minute"]["available"],1440)
        self.assertEqual(rows["core_recorder_coverage_7d"]["health"],"ERROR")
        self.assertIsNone(rows["core_recorder_coverage_7d"]["available"])

    def test_partial_live_requires_separate_shadow_recovery(self):
        end=START+timedelta(minutes=15)
        target=START+timedelta(minutes=14)
        rows=[dict(row(START,m),incomplete=m==14) for m in range(15)]
        counts, invalid, partial=minute_source_counts(rows,START,end,ZONE,include_quality=True)
        self.assertEqual(partial,{target})
        self.assertEqual(invalid,0)
        self.assertEqual(minute_source_coverage(rows,START,end,ZONE)["written_minutes"],15)
        before=research_minute_coverage(counts,set(),START,end,incomplete=partial)
        self.assertEqual(before["original_complete_quarters"],0)
        self.assertEqual(before["unresolved_minutes"],1)
        after=research_minute_coverage(counts,{target},START,end,incomplete=partial)
        self.assertEqual(after["original_unique_minutes"],14)
        self.assertEqual(after["recovered_incomplete_live_minutes"],1)
        self.assertEqual(after["shadow_completed_quarters"],1)
        self.assertFalse(after["eligible_for_live_settlement"])
        rows.append(dict(row(START,14),incomplete=False))
        counts, _, partial=minute_source_counts(rows,START,end,ZONE,include_quality=True)
        self.assertFalse(partial)
        dup=research_minute_coverage(counts,{target},START,end,incomplete=partial)
        self.assertEqual(dup["research_complete_quarters"],0)
        self.assertEqual(dup["duplicate_minutes"],1)
