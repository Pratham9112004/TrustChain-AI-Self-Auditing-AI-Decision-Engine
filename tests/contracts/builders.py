"""Test builders: the hand-written examples and a minimal valid APPROVE trace.

Tests mutate plain dicts, then ``seal()`` recomputes what is derived from the rest of the
trace (the hashes that bind it to its inputs, the confidence breakdown, the verdict's
warnings and code, and the summary), so each test exercises exactly one broken invariant.
Blockers are never derived: a test that changes the findings says which blockers follow.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from core.contracts import (
    AuditTrace,
    Blocker,
    Claim,
    ClaimVerification,
    Conflict,
    DecisionProposal,
    Evidence,
    MissingInfo,
    PolicyResult,
    PolicyRule,
    SelfConsistency,
    Source,
    compute_input_fingerprint,
    compute_warnings,
    content_hash,
    decide_verdict,
    score_confidence,
)
from core.contracts.confidence import METHOD
from core.explain import TemplateSummarizer

#: Reliability given to a source type the trace's breakdown does not list yet.
DEFAULT_RELIABILITY = 0.5

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "docs" / "examples"
SCHEMAS = ROOT / "docs" / "schemas"

T0 = "2026-11-03T10:00:00Z"


def load_example(name: str) -> dict[str, Any]:
    return json.loads((EXAMPLES / f"{name}.example.json").read_text(encoding="utf-8"))


def _many(model: Any, items: Any) -> tuple[Any, ...]:
    return tuple(model.model_validate(x) for x in items or ())


def rescore(trace: dict[str, Any]) -> dict[str, Any]:
    """Replace the verdict's confidence with what ``score_confidence`` makes of the trace,
    keeping its threshold, weights and source reliabilities (new source types get
    ``DEFAULT_RELIABILITY``). The blockers are left alone, so a test that changes the
    findings still has to say whether LOW_CONFIDENCE applies."""
    conf = trace["verdict"]["confidence"]
    sources = _many(Source, trace.get("sources"))
    known = conf.get("source_reliability", {})
    reliability = {s.source_type: known.get(s.source_type, DEFAULT_RELIABILITY) for s in sources}
    known_method = conf["method"] == METHOD
    weights = {c["name"]: c["weight"] for c in conf["components"]} if known_method else {}
    consistency = trace.get("self_consistency")
    breakdown = score_confidence(
        proposal=DecisionProposal.model_validate(trace["proposal"]),
        observations=_many(Claim, trace.get("observations")),
        verifications=_many(ClaimVerification, trace.get("verifications")),
        evidence=_many(Evidence, trace.get("evidence")),
        sources=sources,
        conflicts=_many(Conflict, trace.get("conflicts")),
        policy_rules=tuple(
            TypeAdapter(PolicyRule).validate_python(r) for r in trace.get("policy_rules", ())
        ),
        policy_results=_many(PolicyResult, trace.get("policy_results")),
        missing_info=_many(MissingInfo, trace.get("missing_info")),
        self_consistency=SelfConsistency.model_validate(consistency) if consistency else None,
        reliability=reliability,
        weights=weights,
        escalation_threshold=conf["escalation_threshold"],
    )
    keep = {k: conf[k] for k in ("agent_reliability",) if k in conf}
    trace["verdict"]["confidence"] = {**breakdown.model_dump(mode="json"), **keep}
    return trace


def derive_verdict(trace: dict[str, Any]) -> dict[str, Any]:
    """Set the verdict's warnings and code from the findings and the listed blockers."""
    proposal = DecisionProposal.model_validate(trace["proposal"])
    warnings = compute_warnings(
        proposed_decision=proposal.proposed_decision,
        policy_results=_many(PolicyResult, trace.get("policy_results")),
        conflicts=_many(Conflict, trace.get("conflicts")),
        missing_info=_many(MissingInfo, trace.get("missing_info")),
        verifications=_many(ClaimVerification, trace.get("verifications")),
    )
    blockers = _many(Blocker, trace["verdict"].get("blockers"))
    trace["verdict"]["warnings"] = [w.model_dump(mode="json") for w in warnings]
    trace["verdict"]["code"] = decide_verdict(blockers, warnings).value
    return trace


def summarize(trace: dict[str, Any]) -> dict[str, Any]:
    """Give the trace the template summary of itself (replacing any summary it has)."""
    trace["summary"] = None
    draft = AuditTrace.model_validate(trace)
    trace["summary"] = TemplateSummarizer().summarize(draft).model_dump(mode="json")
    return trace


def seal(
    trace: dict[str, Any],
    *,
    rescore_confidence: bool = True,
    derive: bool = True,
) -> dict[str, Any]:
    """Recompute proposal_hash, input_fingerprint and, unless told not to, the confidence
    breakdown (``rescore_confidence``) and the verdict's warnings and code (``derive``)
    after a mutation. A summary already present is dropped unless ``derive`` is False:
    it described the trace before the mutation."""
    proposal = DecisionProposal.model_validate(trace["proposal"])
    trace["proposal_hash"] = proposal.content_hash()
    sources = tuple(Source.model_validate(s) for s in trace["sources"])
    consistency = trace.get("self_consistency")
    samples = [s["proposal_hash"] for s in consistency["samples"]] if consistency else ()
    trace["input_fingerprint"] = compute_input_fingerprint(trace["proposal_hash"], sources, samples)
    if rescore_confidence:
        rescore(trace)
    if derive:
        derive_verdict(trace)
        trace.pop("summary", None)
    return trace


def build(
    trace: dict[str, Any], *, rescore_confidence: bool = True, derive: bool = True
) -> AuditTrace:
    return AuditTrace.model_validate(
        seal(trace, rescore_confidence=rescore_confidence, derive=derive)
    )


def build_summarized(trace: dict[str, Any]) -> AuditTrace:
    """``build`` plus the template summary: a trace an AuditedDecision can carry."""
    return AuditTrace.model_validate(summarize(seal(trace)))


def expect_invalid(
    trace: dict[str, Any], match: str, *, rescore_confidence: bool = True, derive: bool = True
) -> None:
    with pytest.raises(ValidationError, match=match):
        build(trace, rescore_confidence=rescore_confidence, derive=derive)


def evidence(eid: str, content: str, source_id: str = "src_1") -> dict[str, Any]:
    return {
        "id": eid,
        "content": content,
        "content_hash": content_hash(content),
        "provenance": {
            "source_id": source_id,
            "locator": "field:amount",
            "extraction_method": "structured_field",
            "extractor": "test-adapter",
            "extractor_version": "1.0.0",
            "extracted_at": T0,
        },
    }


def step(sid: str, order: int, kind: str, inputs=(), outputs=()) -> dict[str, Any]:
    return {
        "id": sid,
        "order": order,
        "kind": kind,
        "summary": f"{kind} step",
        "inputs": list(inputs),
        "outputs": list(outputs),
    }


def minimal_trace_dict() -> dict[str, Any]:
    """Smallest interesting valid trace: one supported claim, one passing rule, APPROVE."""
    return {
        "schema_version": "1.0",
        "trace_id": "trc_min",
        "proposal_hash": "sha256:" + "0" * 64,
        "input_fingerprint": "sha256:" + "0" * 64,
        "component_versions": {
            "auditor": "0.1.0",
            "policy_pack": "test@1.0.0",
            "verifier": "exact@1.0.0",
            "confidence": "evidence_confidence@1.0.0",
        },
        "run": {"run_id": "run_min", "started_at": T0, "finished_at": T0},
        "proposal": {
            "id": "prop_p1",
            "agent_id": "test-agent",
            "agent_version": "1.0.0",
            "task": {"kind": "demo", "case_id": "C-1"},
            "proposed_decision": "approve",
            "claims": [{"id": "clm_x", "field": "x.amount", "value": 10, "evidence_ids": ["ev_1"]}],
            "evidence_refs": ["ev_1"],
            "rationale": {"text": "x is 10 [clm_x] per [ev_1].", "cited_ids": ["clm_x", "ev_1"]},
            "submitted_at": T0,
        },
        "sources": [
            {
                "id": "src_1",
                "source_type": "record",
                "case_id": "C-1",
                "received_at": T0,
                "content_hash": content_hash("raw"),
            }
        ],
        "evidence": [evidence("ev_1", "amount: 10")],
        "observations": [
            {"id": "obs_x", "field": "x.amount", "value": 10, "evidence_ids": ["ev_1"]}
        ],
        "verifications": [
            {
                "id": "cv_x",
                "claim_id": "clm_x",
                "status": "supported",
                "layer": "deterministic",
                "observation_ids": ["obs_x"],
                "checked_evidence_ids": ["ev_1"],
                "method": "exact",
                "method_version": "1.0.0",
                "explanation": "Cited evidence states 10.",
            }
        ],
        "policy_rules": [
            {
                "id": "rule_max_x",
                "kind": "threshold",
                "version": "1.0.0",
                "description": "x must not exceed 100.",
                "field": "x.amount",
                "operator": "le",
                "operand": 100,
                "severity": "hard",
                "on_fail": "deny",
                "on_missing": "escalate",
            }
        ],
        "policy_results": [
            {
                "id": "pr_max_x",
                "rule_id": "rule_max_x",
                "rule_version": "1.0.0",
                "status": "pass",
                "claim_ids": ["obs_x"],
                "evidence_ids": ["ev_1"],
                "observed_value": 10,
                "effect": None,
            }
        ],
        "steps": [
            step("step_1", 1, "resolve_references", ["prop_p1"], ["src_1", "ev_1"]),
            step("step_2", 2, "observe", ["ev_1"], ["obs_x"]),
            step("step_3", 3, "verify_claims", ["clm_x", "obs_x"], ["cv_x"]),
            step("step_4", 4, "evaluate_policy", ["rule_max_x", "obs_x"], ["pr_max_x"]),
            step("step_5", 5, "decide", ["step_4", "cv_x"], ["vd_1"]),
        ],
        "verdict": {
            "id": "vd_1",
            "proposal_id": "prop_p1",
            "proposed_decision": "approve",
            "code": "allow",
            "blockers": [],
            "warnings": [],
            # Exactly what score_confidence makes of this trace. The threshold is 0, so
            # tests that add findings decide LOW_CONFIDENCE themselves.
            "confidence": {
                "overall": 0.948683,
                "method": "evidence_product_v1",
                "components": [
                    {
                        "name": "claim_support",
                        "value": 1.0,
                        "weight": 1.0,
                        "explanation": "1 of 1 agent claim(s) supported deterministically.",
                        "refs": [],
                    },
                    {
                        "name": "source_reliability",
                        "value": 0.9,
                        "weight": 0.5,
                        "explanation": "The claim rests on src_1 (record 0.90).",
                        "refs": ["src_1"],
                    },
                    {
                        "name": "conflict",
                        "value": 1.0,
                        "weight": 1.0,
                        "explanation": "No conflicting evidence.",
                        "refs": [],
                    },
                    {
                        "name": "completeness",
                        "value": 1.0,
                        "weight": 1.0,
                        "explanation": "Every required field is established.",
                        "refs": [],
                    },
                    {
                        "name": "policy_flags",
                        "value": 1.0,
                        "weight": 0.5,
                        "explanation": "No rule flagged.",
                        "refs": [],
                    },
                ],
                "escalation_threshold": 0.0,
                "source_reliability": {"record": 0.9},
                "calibration": "uncalibrated",
            },
            "rationale": {
                "text": "Supported [cv_x] and within policy [pr_max_x].",
                "cited_ids": ["cv_x", "pr_max_x"],
                "generator": "template",
                "generator_version": "1.0.0",
            },
        },
    }
