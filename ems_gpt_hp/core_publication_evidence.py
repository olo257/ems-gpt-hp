"""Independently verify the additive schema-v1 publication link from Core.

Hashes and counts bind the selected solver call; they do not prove final SQL
fields, finalized PPD flows, whole-image identity, actuals or optimality.
"""
from hashlib import sha256
import json
import re

HEX = re.compile(r"[0-9a-f]{64}")
LINK = "SELECTED_OPTIMIZER_V1"
RUNTIME = "CORE_RUNTIME_SOURCE_V1"


def hex_digest(value):
    return isinstance(value, str) and HEX.fullmatch(value) is not None


def runtime_status(payload):
    if "runtime_provenance" not in payload:
        return "LEGACY_MISSING"
    r = payload["runtime_provenance"]
    if not isinstance(r, dict) or r.get("contract") != RUNTIME:
        return "INVALID"
    if r.get("status") == "UNAVAILABLE":
        return "UNAVAILABLE"
    backend = payload.get("optimizer_backend")
    if (r.get("status") != "AVAILABLE" or not isinstance(backend,dict)
            or r.get("backend") not in ("python","cython_v1","cython_v2")
            or r["backend"] != backend.get("name")
            or not all(hex_digest(r.get(k)) for k in ("python_source_sha256","solver_artifact_sha256"))
            or type(r.get("python_source_count")) is not int or r["python_source_count"] <= 0):
        return "INVALID"
    for k in ("app_version","planner_version","python_version","architecture","solver_artifact"):
        value = r.get(k)
        if not isinstance(value,str) or not 1<=len(value)<=256 or any(c in value for c in "/\\\0"):
            return "INVALID"
    if not r["solver_artifact"].startswith("planner_dispatch_"):
        return "INVALID"
    if r["backend"]=="cython_v2":
        kernel=r.get("native_kernel_artifact")
        if (not isinstance(kernel,str) or not 1<=len(kernel)<=256
                or not kernel.startswith("planner_dense_kernel_v2.")
                or any(c in kernel for c in "/\\\0") or not hex_digest(r.get("native_kernel_sha256"))):
            return "INVALID"
    elif "native_kernel_sha256" in r or "native_kernel_artifact" in r:
        return "INVALID"
    # This is an attested-by-source fingerprint, not independently verified
    # against an image or repository.
    return "DECLARED_FINGERPRINT"


def optimizer_digest(entry):
    subset = {k: entry[k] for k in ("sequence","stage","optimizer_inputs","optimizer_result")}
    return sha256(json.dumps(subset,ensure_ascii=False,sort_keys=True,separators=(",",":"),
                             allow_nan=False).encode("utf-8")).hexdigest()


def linked_entry(payload, slot_count):
    """Return bounded status and selected entry index (never an inferred link)."""
    if "publication_evidence" not in payload:
        return "LEGACY_UNBOUND", None
    m = payload["publication_evidence"]
    if not isinstance(m,dict) or m.get("contract") != LINK:
        return "INVALID_LINK",None
    if m.get("status") == "UNAVAILABLE":
        return "UNAVAILABLE",None
    result, stages = payload.get("result"),payload.get("stages")
    if (m.get("status") != "LINKED" or payload.get("status") != "PUBLISHED"
            or payload.get("complete") is not True or not isinstance(result,dict)
            or not isinstance(stages,list) or not all(isinstance(s,dict) for s in stages)):
        return "INVALID_LINK",None
    if (not isinstance(m.get("run_id"),str) or not m["run_id"]
            or m["run_id"] != payload.get("run_id") or m["run_id"] != result.get("run_id")
            or type(m.get("optimizer_sequence")) is not int or m["optimizer_sequence"] <= 0
            or not hex_digest(m.get("optimizer_sha256"))
            or type(slot_count) is not int or slot_count <= 0
            or any(type(n) is not int or n != slot_count for n in
                   (m.get("expected_slots"),m.get("published_slots"),result.get("rows")))):
        return "INVALID_LINK",None
    accepted=[s for s in stages if s.get("stage")=="VALIDATE" and s.get("status")=="ACCEPTED"]
    if len(accepted)!=1 or type(accepted[0].get("rows")) is not int or accepted[0]["rows"]!=slot_count:
        return "INVALID_LINK",None
    matches=[(i,s) for i,s in enumerate(stages) if s.get("sequence")==m["optimizer_sequence"]]
    if len(matches)!=1:
        return "INVALID_LINK",None
    i,entry=matches[0]
    try:
        if (type(entry.get("sequence")) is not int or entry.get("status")!="OK"
                or not isinstance(entry.get("stage"),str) or entry["stage"]!=m.get("optimizer_stage")
                or not isinstance(entry.get("optimizer_inputs"),dict)
                or not isinstance(entry.get("optimizer_result"),dict)):
            return "INVALID_LINK",None
        rows=entry["optimizer_inputs"].get("rows")
        flows=entry["optimizer_result"].get("flows")
        if not isinstance(rows,list) or not isinstance(flows,list) or len(rows)!=slot_count or len(flows)!=slot_count:
            return "INVALID_LINK",None
        if optimizer_digest(entry)!=m["optimizer_sha256"]:
            return "INVALID_LINK",None
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
        return "INVALID_LINK",None
    return "LINKED",i
