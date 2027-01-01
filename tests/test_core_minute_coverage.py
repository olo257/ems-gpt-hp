from datetime import datetime, timedelta, timezone
import unittest
from zoneinfo import ZoneInfo
from ems_gpt_hp.core_settlement import minute_source_coverage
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
