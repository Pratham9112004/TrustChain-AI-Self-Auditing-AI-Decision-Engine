"""DecisionProposal: well-formedness of untrusted agent input (ADR-002)."""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from core.contracts import DecisionProposal, ToolCall


def _invalid(proposal: dict, match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        DecisionProposal.model_validate(proposal)


def test_minimal_proposal_is_valid(proposal):
    p = DecisionProposal.model_validate(proposal)
    assert p.local_ids() == {"prop_p1", "clm_x"}


def test_content_hash_is_stable_and_tamper_evident(proposal):
    a = DecisionProposal.model_validate(proposal)
    assert (
        a.content_hash() == DecisionProposal.model_validate(copy.deepcopy(proposal)).content_hash()
    )
    proposal["context"] = {"note": "edited"}
    assert DecisionProposal.model_validate(proposal).content_hash() != a.content_hash()


def test_agent_claims_must_use_clm_prefix(proposal):
    proposal["claims"][0]["id"] = "obs_x"
    proposal["rationale"] = {"text": "ok"}
    _invalid(proposal, "agent claims must use the 'clm_' prefix")


def test_ids_must_be_unique(proposal):
    proposal["claims"].append(copy.deepcopy(proposal["claims"][0]))
    _invalid(proposal, "duplicate ids among proposal, claims and tool calls")


def test_evidence_refs_must_be_unique(proposal):
    proposal["evidence_refs"] = ["ev_1", "ev_1"]
    _invalid(proposal, "duplicate evidence_refs")


def test_derived_from_must_resolve_inside_the_proposal(proposal):
    proposal["claims"].append(
        {"id": "clm_y", "field": "a", "value": 1, "derived_from": ["clm_ghost"], "derivation": "f"}
    )
    _invalid(proposal, "clm_y: derived_from unknown claim clm_ghost")


def test_claim_citations_must_be_in_the_bibliography(proposal):
    proposal["evidence_refs"] = []
    proposal["rationale"] = {"text": "ok"}
    _invalid(proposal, "cites ev_1, which is not in evidence_refs")


def test_agent_derivation_cycle(proposal):
    proposal["claims"] += [
        {"id": "clm_a", "field": "a", "value": 1, "derived_from": ["clm_b"], "derivation": "f"},
        {"id": "clm_b", "field": "b", "value": 1, "derived_from": ["clm_a"], "derivation": "f"},
    ]
    _invalid(proposal, "claim clm_a is part of a derivation cycle")


def test_agent_rationale_cannot_cite_auditor_nodes(proposal):
    proposal["rationale"] = {"text": "see [cv_x]", "cited_ids": ["cv_x"]}
    _invalid(proposal, "an agent cannot cite 'cv' nodes")


def test_agent_rationale_citing_own_nodes_must_resolve(proposal):
    proposal["rationale"] = {"text": "see [clm_ghost]", "cited_ids": ["clm_ghost"]}
    _invalid(proposal, "rationale cites clm_ghost, which is not in this proposal")


def test_agent_may_cite_store_records_and_rules_without_resolution(proposal):
    proposal["rationale"] = {
        "text": "per [ev_elsewhere] and [rule_service.max_cost_share] and [src_x]",
        "cited_ids": ["ev_elsewhere", "rule_service.max_cost_share", "src_x"],
    }
    DecisionProposal.model_validate(proposal)  # resolution is the auditor's job


def test_rationale_inline_citations_must_be_declared(proposal):
    proposal["rationale"] = {"text": "see [clm_x]", "cited_ids": []}
    _invalid(proposal, "rationale cites undeclared ids")


def test_rationale_generator_fields_go_together(proposal):
    proposal["rationale"]["generator"] = "llm:some-model"
    _invalid(proposal, "generator and generator_version go together")


def test_rationale_cannot_list_a_citation_twice(proposal):
    proposal["rationale"]["cited_ids"] = ["clm_x", "clm_x", "ev_1"]
    _invalid(proposal, "lists a cited id twice")


def test_context_must_be_json(proposal):
    proposal["context"] = {"nested": {"ok": [1, 2.5, None, True]}}
    DecisionProposal.model_validate(proposal)
    proposal["context"] = {"bad": object()}
    _invalid(proposal, "context")


def test_failed_tool_call_cannot_have_outputs():
    base = {"id": "tc_1", "tool": "lookup", "called_at": "2026-11-03T10:00:00Z"}
    ToolCall.model_validate({**base, "status": "error"})
    with pytest.raises(ValidationError, match="a failed call cannot have outputs"):
        ToolCall.model_validate({**base, "status": "error", "result_source_ids": ["src_1"]})


def test_task_kind_selects_the_plugin(proposal):
    proposal["task"]["kind"] = "Select Service"
    _invalid(proposal, "task.kind")
