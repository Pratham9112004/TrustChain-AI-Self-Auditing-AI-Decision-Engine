"""Phase 1 contract additions: compute_blockers, external_refs, AuditedDecision."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.contracts import AuditedDecision, Decision, DecisionProposal, compute_blockers
from tests.contracts.builders import build


def test_free_compute_blockers_is_the_trace_definition(example_trace):
    t = example_trace
    free = compute_blockers(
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


def test_external_refs_are_everything_the_agent_points_at_outside_its_proposal(example):
    p = DecisionProposal.model_validate(example["proposal"])
    refs = p.external_refs()
    assert refs == tuple(sorted(refs))
    assert set(refs).isdisjoint(p.local_ids())
    assert set(p.evidence_refs) <= set(refs)
    assert "ev_employer_letter" in refs  # cited by a claim, does not exist
    assert "rule_loan.max_dti" in refs  # cited by the rationale
    assert "src_bureau_2026_11" in refs  # a tool call's result source


def test_external_refs_skip_the_agents_own_ids(proposal):
    p = DecisionProposal.model_validate(proposal)
    assert p.external_refs() == ("ev_1",)  # the rationale also cites clm_x, which is local


def test_audited_decision_round_trips_through_json(example_trace):
    d = AuditedDecision.from_trace(example_trace)
    assert AuditedDecision.model_validate_json(d.model_dump_json()) == d
    assert d.verdict is example_trace.verdict
    assert d.trace_id == example_trace.trace_id


def test_requires_human_only_for_escalations(example_trace, minimal):
    assert AuditedDecision.from_trace(example_trace).requires_human
    approved = AuditedDecision.from_trace(build(minimal))
    assert approved.decision is Decision.APPROVE
    assert not approved.requires_human


def test_top_level_fields_must_match_the_trace(example_trace):
    with pytest.raises(ValidationError, match="trace_id"):
        AuditedDecision(trace_id="trc_other", decision="escalate_to_human", trace=example_trace)
    with pytest.raises(ValidationError, match="decision"):
        AuditedDecision(trace_id=example_trace.trace_id, decision="approve", trace=example_trace)
