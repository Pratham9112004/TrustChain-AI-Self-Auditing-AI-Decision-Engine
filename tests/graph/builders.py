"""Traces for graph tests: the verified example, a live audit, and small variants."""

from __future__ import annotations

import copy
from typing import Any

from core.contracts import AuditTrace, Outcome
from core.engine import InMemoryEvidenceStore
from tests.contracts.builders import build, evidence, load_example, minimal_trace_dict, step
from tests.engine.builders import claim, pipeline, proposal
from tests.evidence.builders import json_extraction, text_extraction

GHOST = "ev_ghost"


def example_trace() -> AuditTrace:
    return AuditTrace.model_validate(load_example("audit_trace"))


def example_outcome() -> Outcome:
    return Outcome.model_validate(load_example("outcome"))


def live_audit() -> tuple[AuditTrace, InMemoryEvidenceStore]:
    """A real pipeline audit (stub verifier) over adapter-ingested evidence.

    Claims: ``clm_total`` cites the text excerpt, ``clm_amount`` cites the JSON excerpt,
    ``clm_sum`` is derived from both, ``clm_ghost`` cites evidence that does not exist.
    """
    text, data = text_extraction(), json_extraction()
    store = InMemoryEvidenceStore()
    store.ingest(text)
    store.ingest(data)
    claims = [
        claim("clm_total", text.evidence[0].id, field="x.total", value="412.50 EUR"),
        claim("clm_amount", data.by_pointer("/amount").id, value=412.5),
        claim("clm_sum", field="x.sum", value=825.0).model_copy(
            update={"derived_from": ("clm_total", "clm_amount"), "derivation": "sum_v1"}
        ),
        claim("clm_ghost", GHOST, field="x.ghost", value=True),
    ]
    trace = pipeline(store).audit(proposal(claims)).trace
    return trace, store


def contradicted_trace() -> AuditTrace:
    """Minimal trace where the agent's claim (11) contradicts its own citation (10)."""
    t = minimal_trace_dict()
    t["proposal"]["claims"][0]["value"] = 11
    t["verifications"][0].update(status="contradicted", explanation="Evidence says 10, not 11.")
    vd = t["verdict"]
    vd.update(
        decision="escalate_to_human", blockers=[{"code": "claim_contradicted", "subject": "cv_x"}]
    )
    return build(t)


def conflict_trace(
    *,
    kind: str = "value_mismatch",
    y_field: str = "x.amount",
    y_value: Any = 12,
    resolved: bool = True,
) -> AuditTrace:
    """Minimal trace plus ``obs_y`` (read from ``ev_2``), in conflict with clm_x/obs_x (10)."""
    t = copy.deepcopy(minimal_trace_dict())
    t["evidence"].append(evidence("ev_2", "amount (bank): 12"))
    t["observations"].append(
        {"id": "obs_y", "field": y_field, "value": y_value, "evidence_ids": ["ev_2"]}
    )
    fields = ["x.amount"] if kind == "value_mismatch" else ["x.amount", y_field]
    conflict: dict[str, Any] = {
        "id": "cf_xy",
        "kind": kind,
        "fields": fields,
        "claim_ids": ["clm_x", "obs_x", "obs_y"],
        "severity": 0.5,
        "description": "Receipt and bank disagree.",
        "resolution": None,
    }
    if resolved:
        conflict["resolution"] = {
            "method": "reliability_vote_v1",
            "chosen_claim_id": "obs_x",
            "rationale": "The receipt source is more reliable.",
        }
    t["conflicts"] = [conflict]
    t["steps"] = [
        step("step_1", 1, "resolve_references", ["prop_p1"], ["src_1", "ev_1", "ev_2"]),
        step("step_2", 2, "observe", ["ev_1", "ev_2"], ["obs_x", "obs_y"]),
        step("step_3", 3, "verify_claims", ["clm_x", "obs_x"], ["cv_x"]),
        step("step_4", 4, "detect_conflicts", ["clm_x", "obs_x", "obs_y"], ["cf_xy"]),
        step("step_5", 5, "evaluate_policy", ["rule_max_x", "obs_x"], ["pr_max_x"]),
        step("step_6", 6, "decide", ["step_5", "cv_x"], ["vd_1"]),
    ]
    if not resolved:
        t["verdict"].update(
            decision="escalate_to_human",
            blockers=[{"code": "unresolved_conflict", "subject": "cf_xy"}],
        )
    return build(t)
