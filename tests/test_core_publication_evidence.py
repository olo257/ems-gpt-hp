"""Synthetic producer/consumer wire contract, no real Core traces."""
import copy
import unittest
from test_core_replay_archive import ATTEMPT, RUN, raw
from test_core_trace_audit import audited_fixture
from ems_gpt_hp.core_trace_audit import audit_trace
from ems_gpt_hp.core_publication_evidence import optimizer_digest, runtime_status, linked_entry


def linked_fixture():
    p=audited_fixture()
    for i,stage in enumerate(p["stages"],1):stage["sequence"]=i
    chosen=p["stages"][2]
    # A later alternative may even fail the physics checks. Do not select it.
    other=copy.deepcopy(chosen);other["sequence"]=4;other["stage"]="LATER_OPTIONAL_SALE"
    other["optimizer_result"]["objective_pln"]-=1
    p["stages"] += [other,dict(sequence=5,stage="VALIDATE",status="ACCEPTED",rows=8)]
    p["result"]=dict(run_id=RUN,rows=8)
    p["publication_evidence"]=dict(contract="SELECTED_OPTIMIZER_V1",status="LINKED",
        run_id=RUN,published_slots=8,expected_slots=8,optimizer_sequence=3,
        optimizer_stage=chosen["stage"],optimizer_sha256=optimizer_digest(chosen))
    p["optimizer_backend"]=dict(name="cython_v2",reason="NATIVE_VALIDATED")
    p["runtime_provenance"]=dict(contract="CORE_RUNTIME_SOURCE_V1",status="AVAILABLE",app_version="0.41.7",
        planner_version="CORE_0_40_83",backend="cython_v2",architecture="aarch64",
        python_version="3.13.2",python_source_count=60,python_source_sha256="b"*64,
        solver_artifact_sha256="c"*64,solver_artifact="planner_dispatch_cython_v2.py",
        native_kernel_sha256="d"*64,native_kernel_artifact="planner_dense_kernel_v2.so")
    return p


class LinkTest(unittest.TestCase):
    def audit(self,p):return audit_trace(raw(p),ATTEMPT,RUN)
    def test_select_known_result_even_when_other_call_fails(self):
        r=self.audit(linked_fixture())
        self.assertEqual(r["publication"],"LINKED_CHECKS_PASSED")
        self.assertEqual(r["outcome"],"VIOLATION")
        self.assertEqual(r["runtime"],"DECLARED_FINGERPRINT")
    def test_old_traces_not_reconstructed(self):
        r=self.audit(audited_fixture())
        self.assertEqual((r["publication"],r["runtime"]),("LEGACY_UNBOUND","LEGACY_MISSING"))
    def test_missing_and_invalid_marker(self):
        for v in (None,{},{"contract":"UNKNOWN","status":"LINKED"}):
            p=linked_fixture();p["publication_evidence"]=v
            self.assertEqual(self.audit(p)["publication"],"INVALID_LINK")
    def test_invalid_run_and_counts(self):
        for k,v in (("run_id",ATTEMPT),("expected_slots",7),("published_slots",False),
                    ("optimizer_sequence",True),("optimizer_stage","LATER_OPTIONAL_SALE"),
                    ("optimizer_sha256","x"*64)):
            with self.subTest(field=k):
                p=linked_fixture();p["publication_evidence"][k]=v
                self.assertEqual(self.audit(p)["publication"],"INVALID_LINK")
    def test_tampering_with_input_or_output(self):
        for key in ("optimizer_inputs","optimizer_result"):
            p=linked_fixture();p["stages"][2][key]["tampered"]=1
            self.assertEqual(self.audit(p)["publication"],"INVALID_LINK")
    def test_valid_hash_is_not_physical_pass(self):
        p=linked_fixture();e=p["stages"][2];e["optimizer_result"]["objective_pln"]+=100
        p["publication_evidence"]["optimizer_sha256"]=optimizer_digest(e)
        self.assertEqual(self.audit(p)["publication"],"LINKED_VIOLATION")
    def test_valid_hash_but_incomplete_solver(self):
        p=linked_fixture();e=p["stages"][2];del e["optimizer_inputs"]["eta_c"]
        p["publication_evidence"]["optimizer_sha256"]=optimizer_digest(e)
        self.assertEqual(self.audit(p)["publication"],"LINKED_INCOMPLETE_EVIDENCE")
    def test_duplicate_sequence(self):
        p=linked_fixture();p["stages"][3]["sequence"]=3
        self.assertEqual(self.audit(p)["publication"],"INVALID_LINK")
    def test_validation_must_be_accepted(self):
        p=linked_fixture();p["stages"][-1]["status"]="REJECTED"
        self.assertEqual(self.audit(p)["publication"],"INVALID_LINK")
    def test_result_must_match(self):
        p=linked_fixture();p["result"]["rows"]=7
        self.assertEqual(self.audit(p)["publication"],"INVALID_LINK")
    def test_unavailable_never_guessed(self):
        p=linked_fixture();p["publication_evidence"]["status"]="UNAVAILABLE"
        self.assertEqual(self.audit(p)["publication"],"UNAVAILABLE")
    def test_runtime_is_declared_not_verified(self):
        for k,v in (("python_source_sha256",""),("backend","python"),("architecture","/private/path"),
                    ("python_source_count",True),("solver_artifact","other.so"),("native_kernel_sha256",None),
                    ("native_kernel_artifact","other.so")):
            p=linked_fixture();p["runtime_provenance"][k]=v
            self.assertEqual(runtime_status(p),"INVALID")
        p=linked_fixture();p["runtime_provenance"]["status"]="UNAVAILABLE"
        self.assertEqual(runtime_status(p),"UNAVAILABLE")
    def test_digest_matches_stable_core_wire_vector(self):
        e=dict(sequence=3,stage="PRIMARY_BUY",optimizer_inputs={"rows":[{"slot_start_utc":"2026-12-28T12:00:00","note":"żółć"}]},
               optimizer_result={"flows":[{"soc_end_pct":40.0}],"objective_pln":-0.0})
        # Calculated independently against Core's encode_evidence/digest.
        self.assertEqual(optimizer_digest(e),"6b147dcbe7ba6bd8b6f143764a29c2117aa38de28d16cf5b9130df3c833caa32")
