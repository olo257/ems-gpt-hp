from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from unittest import TestCase
from ems_gpt_hp.research_reporting import preview, operations
from ems_gpt_hp.history_seed import LIVE_SOURCE, QUARTER_SOURCES

END=datetime(2026,12,30,9,30,tzinfo=timezone.utc)
ZONE=ZoneInfo("Europe/Warsaw")

class ResearchReportingTests(TestCase):
    def row(self,t,**values):
        return dict(slot_start_utc=t,source=LIVE_SOURCE,sample_count=15,expected_samples=15,**values)
    def test_preview_known_zero_and_missing(self):
        rows=[self.row(END-timedelta(days=i),co_electric_kwh=0,outdoor=0) for i in (1,2,3)]
        r=preview(rows,END,ZONE)
        self.assertEqual(len(r["steps"]),192)
        self.assertEqual(r["steps"][0]["candidate_kwh"],0)
        self.assertIsNone(r["steps"][1]["candidate_kwh"])
        self.assertIsNone(r["first_24h_kwh"])
        self.assertFalse(r["actuation"])
    def test_dhw_independent_defrost_and_missing(self):
        t=END-timedelta(minutes=15)
        result=operations([self.row(t,dhw_electric_kwh=0,defrost_sample_minutes=9)],[],[],END,ZONE)
        self.assertEqual(result["dhw_slots"],1)
        self.assertEqual(result["defrost_slots"],1)
        self.assertEqual(result["days"][0]["dhw_kwh"],0)
        self.assertEqual(result["days"][0]["defrost_minutes"],9)
        self.assertIsNone(result["days"][1]["dhw_kwh"])
        self.assertEqual(sum(d["expected_slots"] for d in result["days"]),672)
    def test_dst_window(self):
        end=datetime(2026,10,26,12,tzinfo=timezone.utc)
        r=operations([],[],[],end,ZONE)
        day=next(d for d in r["days"] if d["local_day"]=="2026-10-25")
        self.assertEqual(day["expected_slots"],100)
        self.assertFalse(day["partial"])
