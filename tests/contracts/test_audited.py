"""Phase 1 contract additions: compute_blockers, external_refs, AuditedDecision."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.contracts import (
    AuditedDecision,
    Decision,
    DecisionProposal,
    VerdictCode,
    compute_blockers,
    compute_warnings,
)
from tests.contracts.builders import build, build_summarized


def test_free_compute_blockers_is_the_trace_definition(example_trace):
    t = example_trace
    free = compute_blockers(
        proposed_decision=t.proposal.proposed_decision,
        policy_results=t.policy_results,
        conflicts=t.conflicts,
        missing_info=t.missing_info,
        verifications=t.verifications,
        omissions=t.omissions,
        unresolved_refs=t.unresolved_refs,
        confidence=t.verdict.confidence,
    )
    assert free == t.compute_blockers()
    assert {b.key for b in free} == {b.key for b in t.verdict.blockers}


def test_free_compute_warnings_is_the_trace_definition(example_trace):
    t = example_trace
    free = compute_warnings(
        proposed_decision=t.proposal.proposed_decision,
        policy_results=t.policy_results,
        conflicts=t.conflicts,
        missing_info=t.missing_info,
        verifications=t.verifications,
    )
    assert free == t.compute_warnings() == t.verdict.warnings


def test_external_refs_are_everything_the_agent_points_at_outside_its_proposal(example):
    p = DecisionProposal.model_validate(example["proposal"])
    refs = p.external_refs()
    assert refs == tuple(sorted(refs))
    assert set(refs).isdisjoint(p.local_ids())
    assert set(p.evidence_refs) <= set(refs)
    assert "ev_vendor_sla_letter" in refs  # cited by a claim, does not exist
    assert "rule_service.max_cost_share" in refs  # cited by the rationale
    assert "src_registry_2026_11" in refs  # a tool call's result source


def test_external_refs_skip_the_agents_own_ids(proposal):
    p = DecisionProposal.model_validate(proposal)
    assert p.external_refs() == ("ev_1",)  # the rationale also cites clm_x, which is local


def test_audited_decision_round_trips_through_json(example_trace):
    d = AuditedDecision.from_trace(example_trace)
    assert AuditedDecision.model_validate_json(d.model_dump_json()) == d
    assert d.verdict is example_trace.verdict.code
    assert d.proposed_decision is Decision.APPROVE
    assert d.trace_id == example_trace.trace_id


def test_requires_human_only_for_escalations(example_trace, minimal):
    escalated = AuditedDecision.from_trace(example_trace)
    assert escalated.requires_human and not escalated.may_execute and not escalated.blocked
    allowed = AuditedDecision.from_trace(build_summarized(minimal))
    assert allowed.verdict is VerdictCode.ALLOW
    assert allowed.may_execute and not allowed.requires_human and not allowed.blocked


def _fields(trace, **over):
    vd = trace.verdict
    base = {
        "trace_id": trace.trace_id,
        "verdict": vd.code,
        "proposed_decision": vd.proposed_decision,
        "may_execute": vd.may_execute,
        "trace": trace,
    }
    return {**base, **over}


@pytest.mark.parametrize(
    ("override", "match"),
    [
        ({"trace_id": "trc_other"}, "trace_id"),
        ({"verdict": "allow"}, "verdict"),
        ({"proposed_decision": "deny"}, "proposed_decision"),
        ({"may_execute": True}, "may_execute"),
    ],
)
def test_top_level_fields_must_match_the_trace(example_trace, override, match):
    AuditedDecision(**_fields(example_trace))  # the unmodified fields are valid
    with pytest.raises(ValidationError, match=match):
        AuditedDecision(**_fields(example_trace, **override))


def test_an_audited_decision_needs_a_summary(minimal):
    trace = build(minimal)
    assert trace.summary is None
    with pytest.raises(ValidationError, match="summary"):
        AuditedDecision.from_trace(trace)
