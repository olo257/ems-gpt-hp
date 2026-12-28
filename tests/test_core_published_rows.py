import copy
import unittest
from test_core_publication_evidence import linked_fixture
from test_core_replay_archive import ATTEMPT, RUN, raw
from ems_gpt_hp.core_trace_audit import audit_trace
from ems_gpt_hp.core_published_rows import FIELDS, row_digest

def rows_fixture():
    p=linked_fixture()
    entry=p["stages"][2]
    rows=[]
    for slot,flow in zip(entry["optimizer_inputs"]["rows"],entry["optimizer_result"]["flows"]):
        rows.append(dict(slot_start_utc=slot["slot_start_utc"],
            **{k: str(round(float(flow[source]),precision)) for k,(source,precision) in FIELDS.items()}))
    m=dict(contract="PUBLISHED_FLOW_ROWS_V1",status="AVAILABLE",run_id=RUN,
           optimizer_sha256=p["publication_evidence"]["optimizer_sha256"],rows=rows)
    m["rows_sha256"]=row_digest(m)
    p["published_flow_rows"]=m
    return p

class RowTests(unittest.TestCase):
    def audit(self,p):return audit_trace(raw(p),ATTEMPT,RUN)
    def test_projection_is_separate_from_alternative_failures(self):
        r=self.audit(rows_fixture())
        self.assertEqual(r["flow_rows"],"MATCH")
        self.assertEqual(r["outcome"],"VIOLATION")
        self.assertEqual(r["publication"],"LINKED_CHECKS_PASSED")
    def test_legacy_and_unavailable(self):
        self.assertEqual(self.audit(linked_fixture())["flow_rows"],"LEGACY_MISSING")
        p=rows_fixture();p["published_flow_rows"]["status"]="UNAVAILABLE"
        self.assertEqual(self.audit(p)["flow_rows"],"UNAVAILABLE")
    def test_hash_mismatch(self):
        p=rows_fixture();p["published_flow_rows"]["rows"][0]["planned_buy_kwh"]=5
        self.assertEqual(self.audit(p)["flow_rows"],"INVALID")
    def test_valid_hash_but_different_sql_value(self):
        for field in FIELDS:
            p=rows_fixture();m=p["published_flow_rows"];m["rows"][0][field]="1.11"
            m["rows_sha256"]=row_digest(m)
            self.assertEqual(self.audit(p)["flow_rows"],"MISMATCH",field)
    def test_valid_hash_but_wrong_grid_or_missing_field(self):
        for key in ("slot_start_utc","planned_sell_kwh"):
            p=rows_fixture();m=p["published_flow_rows"];del m["rows"][0][key]
            m["rows_sha256"]=row_digest(m)
            self.assertEqual(self.audit(p)["flow_rows"],"INVALID")
    def test_no_inferred_link(self):
        p=rows_fixture();del p["publication_evidence"]
        self.assertEqual(self.audit(p)["flow_rows"],"INVALID")
    def test_wrong_run_or_wrong_count(self):
        for kind in ("run","count"):
            p=rows_fixture();m=p["published_flow_rows"]
            if kind=="run":m["run_id"]=ATTEMPT
            else:m["rows"].pop()
            m["rows_sha256"]=row_digest(m)
            self.assertEqual(self.audit(p)["flow_rows"],"INVALID")
