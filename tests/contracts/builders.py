"""Test builders: the hand-written examples and a minimal valid APPROVE trace.

Tests mutate plain dicts, then ``seal()`` recomputes the hashes that bind a trace to its
inputs, so each test exercises exactly one broken invariant.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from core.contracts import (
    AuditTrace,
    DecisionProposal,
    Source,
    compute_input_fingerprint,
    content_hash,
)

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "docs" / "examples"
SCHEMAS = ROOT / "docs" / "schemas"

T0 = "2026-11-03T10:00:00Z"


def load_example(name: str) -> dict[str, Any]:
    return json.loads((EXAMPLES / f"{name}.example.json").read_text(encoding="utf-8"))


def seal(trace: dict[str, Any]) -> dict[str, Any]:
    """Recompute proposal_hash and input_fingerprint after a mutation."""
    proposal = DecisionProposal.model_validate(trace["proposal"])
    trace["proposal_hash"] = proposal.content_hash()
    sources = tuple(Source.model_validate(s) for s in trace["sources"])
    trace["input_fingerprint"] = compute_input_fingerprint(trace["proposal_hash"], sources)
    return trace


def build(trace: dict[str, Any]) -> AuditTrace:
    return AuditTrace.model_validate(seal(trace))


def expect_invalid(trace: dict[str, Any], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        build(trace)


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
            "confidence": "weighted_mean_v1",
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
            "decision": "approve",
            "blockers": [],
            "confidence": {
                "overall": 0.9,
                "method": "weighted_mean_v1",
                "components": [
                    {
                        "name": "support",
                        "value": 0.9,
                        "weight": 1.0,
                        "explanation": "The only claim is supported.",
                        "refs": ["cv_x"],
                    }
                ],
                "escalation_threshold": 0.7,
            },
            "rationale": {
                "text": "Supported [cv_x] and within policy [pr_max_x].",
                "cited_ids": ["cv_x", "pr_max_x"],
                "generator": "template",
                "generator_version": "1.0.0",
            },
        },
    }
