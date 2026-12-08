"""AuditTrace: the acceptance example, graph views, and one test per integrity invariant."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from pydantic import ValidationError

from core.contracts import AuditTrace, BlockerCode, Decision, Edge, EdgeRelation, VerdictCode
from tests.contracts.builders import build, evidence, expect_invalid, seal

# ---------------------------------------------------------------------- acceptance


def test_hand_written_example_validates(example_trace):
    t = example_trace
    assert t.case_id == "DEC-2026-0042"
    assert t.proposal.proposed_decision is Decision.APPROVE
    assert t.verdict.code is VerdictCode.ESCALATE_TO_HUMAN
    assert not t.verdict.may_execute and t.verdict.requires_human
    assert t.unresolved_refs == ("ev_vendor_sla_letter",)


def test_minimal_approve_trace_validates(minimal):
    t = build(minimal)
    assert t.verdict.code is VerdictCode.ALLOW and t.verdict.may_execute
    assert t.compute_blockers() == () and t.compute_warnings() == ()


def test_example_blockers_are_exactly_the_recomputed_ones(example_trace):
    computed = {b.key for b in example_trace.compute_blockers()}
    assert computed == {
        ("policy_not_evaluable", "pr_support_tier"),
        ("unresolved_conflict", "cf_budget"),
        ("blocking_missing_info", "mi_support_tier"),
        ("unresolved_reference", "ev_vendor_sla_letter"),
        ("low_confidence", None),
    }


# ---------------------------------------------------------------------- graph views


def test_every_auditor_edge_resolves_and_only_agent_edges_dangle(example_trace):
    nodes = example_trace.nodes()
    dangling = [e for e in example_trace.references() if e.target not in nodes]
    assert {e.target for e in dangling} == {"ev_vendor_sla_letter"}
    assert {e.source for e in dangling} == {"prop_selector_0042", "clm_support_tier"}


def test_references_cover_each_relation_kind(example_trace):
    edges = set(example_trace.references())
    assert (
        Edge("ev_requirements_budget", "src_requirements_2026_10", EdgeRelation.EXCERPT_OF) in edges
    )
    assert Edge("cv_budget", "obs_budget", EdgeRelation.COMPARED_WITH) in edges
    assert Edge("tc_registry_pull", "src_registry_2026_11", EdgeRelation.PRODUCED) in edges
    assert Edge("vd_dec_2026_0042", "cf_budget", EdgeRelation.BLOCKED_BY) in edges
    assert Edge("vd_dec_2026_0042", "prop_selector_0042", EdgeRelation.JUDGES) in edges
    assert Edge("pred_rollback_90d", "obs_cost_share", EdgeRelation.USES) in edges
    assert Edge("mi_support_tier", "rule_service.support_tier", EdgeRelation.REQUIRED_BY) in edges
    assert Edge("vd_dec_2026_0042", "cf_budget", EdgeRelation.WEIGHED) in edges
    assert Edge("prop_selector_0042", "rule_service.max_cost_share", EdgeRelation.CITES) in edges
    # unresolved references and LOW_CONFIDENCE never become BLOCKED_BY edges
    blocked = {e.target for e in edges if e.relation is EdgeRelation.BLOCKED_BY}
    assert "ev_vendor_sla_letter" not in blocked


def test_conflict_resolution_is_an_edge(minimal):
    _add_income_conflict(minimal, resolved=True)
    edges = set(build(minimal).references())
    assert Edge("cf_x", "obs_x", EdgeRelation.RESOLVED_TO) in edges


def test_nodes_include_both_parties(example_trace):
    nodes = example_trace.nodes()
    for nid in (
        "prop_selector_0042",
        "clm_budget",
        "tc_registry_pull",
        "obs_cost_share",
        "vd_dec_2026_0042",
    ):
        assert nid in nodes
    assert len(nodes) == 38


def test_usable_claims_are_observations_plus_supported_agent_claims(example_trace):
    usable = example_trace.usable_claim_ids()
    assert {"clm_budget", "clm_monthly_cost", "obs_budget"} <= usable
    assert "clm_support_tier" not in usable


def test_verification_lookup(example_trace):
    assert example_trace.verification_of("clm_support_tier").status.value == "unsupported"
    assert example_trace.verification_of("clm_support_tier").reason.value == (
        "no_resolvable_citation"
    )
    assert example_trace.verification_of("clm_nope") is None


def test_replay_view_excludes_only_run_metadata(minimal):
    a = build(copy.deepcopy(minimal))
    minimal["run"] = {
        "run_id": "run_other",
        "started_at": "2026-12-01T00:00:00Z",
        "finished_at": "2026-12-01T00:00:01Z",
    }
    b = build(minimal)
    assert a != b
    assert a.replay_view() == b.replay_view()
    assert "run" not in a.replay_view()


def test_trace_is_immutable(minimal):
    t = build(minimal)
    with pytest.raises(ValidationError):
        t.trace_id = "trc_other"


# ---------------------------------------------------------------------- binding to inputs


def test_proposal_tampering_breaks_the_hash(minimal):
    t = seal(minimal)
    t["proposal"]["claims"][0]["value"] = 11  # edited after sealing
    with pytest.raises(ValidationError, match="proposal_hash mismatch"):
        AuditTrace.model_validate(t)


def test_source_swap_breaks_the_fingerprint(minimal):
    t = seal(minimal)
    t["sources"][0]["content_hash"] = "sha256:" + "1" * 64
    with pytest.raises(ValidationError, match="input_fingerprint mismatch"):
        AuditTrace.model_validate(t)


def test_source_from_another_case_is_rejected(minimal):
    minimal["sources"][0]["case_id"] = "C-2"
    expect_invalid(minimal, "belongs to case C-2")


def test_shared_reference_source_has_no_case(minimal):
    minimal["sources"][0]["case_id"] = None
    build(minimal)


def test_duplicate_node_ids(minimal):
    minimal["observations"].append(copy.deepcopy(minimal["observations"][0]))
    expect_invalid(minimal, "duplicate id obs_x")


# ---------------------------------------------------------------------- references (ADR-006)


def test_auditor_references_must_resolve(minimal):
    minimal["policy_results"][0]["claim_ids"] = ["obs_ghost"]
    expect_invalid(minimal, "pr_max_x --uses--> obs_ghost: unknown id")


def test_unlisted_dangling_agent_reference(minimal):
    minimal["proposal"]["evidence_refs"].append("ev_ghost")
    expect_invalid(minimal, "agent reference ev_ghost does not resolve")


def test_dangling_agent_reference_listed_is_accepted_but_blocks(minimal):
    minimal["proposal"]["evidence_refs"].append("ev_ghost")
    minimal["unresolved_refs"] = ["ev_ghost"]
    expect_invalid(minimal, "verdict misses blocker")
    minimal["verdict"]["blockers"] = [{"code": "unresolved_reference", "subject": "ev_ghost"}]
    t = build(minimal)
    assert t.compute_blockers()[0].code is BlockerCode.UNRESOLVED_REFERENCE


def test_tool_call_output_must_resolve_or_be_listed(minimal):
    minimal["proposal"]["tool_calls"] = [
        {
            "id": "tc_1",
            "tool": "lookup",
            "called_at": "2026-11-03T09:00:00Z",
            "status": "ok",
            "result_source_ids": ["src_ghost"],
        }
    ]
    expect_invalid(minimal, "agent reference src_ghost does not resolve")


def test_unresolved_refs_cannot_list_resolvable_ids(minimal):
    minimal["unresolved_refs"] = ["ev_1"]
    expect_invalid(minimal, "unresolved_refs lists ev_1")


def test_unresolved_refs_cannot_repeat(minimal):
    minimal["proposal"]["evidence_refs"].append("ev_ghost")
    minimal["unresolved_refs"] = ["ev_ghost", "ev_ghost"]
    expect_invalid(minimal, "unresolved_refs lists an id twice")


def test_confidence_refs_must_resolve_and_be_unique(minimal):
    comp = minimal["verdict"]["confidence"]["components"][0]
    comp["refs"] = ["cv_x", "cv_x"]
    expect_invalid(minimal, "lists a ref twice", rescore_confidence=False)
    comp["refs"] = ["cf_ghost"]
    expect_invalid(minimal, "vd_1 --weighed--> cf_ghost: unknown id", rescore_confidence=False)


def test_verdict_rationale_citations_must_resolve(minimal):
    minimal["verdict"]["rationale"] = {
        "text": "See [ev_ghost].",
        "cited_ids": ["ev_ghost"],
        "generator": "template",
        "generator_version": "1.0.0",
    }
    expect_invalid(minimal, "vd_1 --cites--> ev_ghost: unknown id")


# ---------------------------------------------------------------------- observations


def test_observations_must_use_obs_prefix(minimal):
    minimal["observations"][0]["id"] = "clm_sneaky"
    minimal["policy_results"][0]["claim_ids"] = ["clm_sneaky"]
    minimal["verifications"][0]["observation_ids"] = []
    minimal["verifications"][0]["status"] = "unsupported"
    minimal["verifications"][0]["reason"] = "citation_silent"
    minimal["steps"][1]["outputs"] = []
    expect_invalid(minimal, "observations must use the 'obs_' prefix")


def test_observation_derivation_cycle(minimal):
    minimal["observations"] += [
        {"id": "obs_a", "field": "x.a", "value": 1, "derived_from": ["obs_b"], "derivation": "f"},
        {"id": "obs_b", "field": "x.b", "value": 2, "derived_from": ["obs_a"], "derivation": "f"},
    ]
    minimal["steps"][1]["outputs"] += ["obs_a", "obs_b"]
    expect_invalid(minimal, "observation obs_a is part of a derivation cycle")


# ---------------------------------------------------------------------- verifications


def test_every_agent_claim_needs_one_verification(minimal):
    minimal["verifications"] = []
    minimal["steps"][2]["outputs"] = []
    minimal["verdict"]["confidence"]["components"][0]["refs"] = []
    minimal["verdict"]["rationale"]["text"] = "Within policy [pr_max_x]."
    minimal["verdict"]["rationale"]["cited_ids"] = ["pr_max_x"]
    minimal["steps"][4]["inputs"] = ["step_4"]
    expect_invalid(minimal, "agent claim clm_x has 0 verifications")


def test_two_verifications_of_one_claim(minimal):
    second = copy.deepcopy(minimal["verifications"][0])
    second["id"] = "cv_x2"
    minimal["verifications"].append(second)
    minimal["steps"][2]["outputs"].append("cv_x2")
    expect_invalid(minimal, "agent claim clm_x has 2 verifications")


def test_verification_must_check_every_resolvable_citation(minimal):
    minimal["verifications"][0]["checked_evidence_ids"] = []
    expect_invalid(minimal, "must check exactly the claim's resolvable citations")


def test_no_resolvable_citation_reason_must_match_grounding(minimal):
    v = minimal["verifications"][0]
    v.update(
        status="unsupported",
        reason="no_resolvable_citation",
        observation_ids=[],
        checked_evidence_ids=[],
    )
    expect_invalid(
        minimal, "reason no_resolvable_citation but claim clm_x has resolvable grounding"
    )


def test_claim_with_only_dangling_citations_must_say_so(minimal):
    claim = minimal["proposal"]["claims"][0]
    claim["evidence_ids"] = ["ev_ghost"]
    minimal["proposal"]["evidence_refs"] = ["ev_ghost"]
    minimal["proposal"]["rationale"] = {"text": "x is 10 [clm_x].", "cited_ids": ["clm_x"]}
    minimal["unresolved_refs"] = ["ev_ghost"]
    minimal["verifications"][0]["checked_evidence_ids"] = []
    expect_invalid(minimal, "reason None but claim clm_x has no resolvable grounding")


def test_verification_compares_same_field(minimal):
    minimal["observations"].append(
        {"id": "obs_y", "field": "x.other", "value": 10, "evidence_ids": ["ev_1"]}
    )
    minimal["steps"][1]["outputs"].append("obs_y")
    minimal["verifications"][0]["observation_ids"] = ["obs_y"]
    expect_invalid(minimal, "compares x.amount with obs_y about x.other")


def test_verification_observation_must_come_from_cited_evidence(minimal):
    minimal["evidence"].append(evidence("ev_2", "amount: 10 (copy)"))
    minimal["observations"].append(
        {"id": "obs_y", "field": "x.amount", "value": 10, "evidence_ids": ["ev_2"]}
    )
    minimal["steps"][0]["outputs"].append("ev_2")
    minimal["steps"][1]["outputs"].append("obs_y")
    minimal["verifications"][0]["observation_ids"] = ["obs_y"]
    expect_invalid(minimal, "obs_y is not read from evidence the claim cites")


def test_derived_agent_claim_is_verified_against_derived_observation(minimal):
    p = minimal["proposal"]
    p["claims"].append(
        {
            "id": "clm_double",
            "field": "x.double",
            "value": 20,
            "derived_from": ["clm_x"],
            "derivation": "double_v1",
        }
    )
    minimal["observations"].append(
        {
            "id": "obs_double",
            "field": "x.double",
            "value": 20,
            "derived_from": ["obs_x"],
            "derivation": "double_v1",
        }
    )
    minimal["verifications"].append(
        {
            "id": "cv_double",
            "claim_id": "clm_double",
            "status": "supported",
            "layer": "deterministic",
            "observation_ids": ["obs_double"],
            "method": "recompute",
            "method_version": "1.0.0",
            "explanation": "Recomputed from verified inputs.",
        }
    )
    minimal["steps"][1]["outputs"].append("obs_double")
    minimal["steps"][2]["outputs"].append("cv_double")
    build(minimal)


# ---------------------------------------------------------------------- quotes (principle 9)


def _cite_instead_of_observe(trace: dict[str, Any], start: int, end: int, quote: str) -> None:
    trace["verifications"][0].update(
        observation_ids=[],
        citations=[{"evidence_id": "ev_1", "start": start, "end": end, "quote": quote}],
    )


def test_verification_may_rest_on_a_verbatim_quote(minimal):
    _cite_instead_of_observe(minimal, 8, 10, "10")  # "amount: 10"[8:10]
    t = build(minimal)
    assert t.verifications[0].citations[0].quote == "10"


def test_fabricated_quote_is_rejected(minimal):
    _cite_instead_of_observe(minimal, 0, 2, "10")  # the text there is "am"
    expect_invalid(minimal, r"quote '10' is not ev_1\[0:2\] \(fabricated span\)")


def test_quote_past_the_end_of_the_excerpt_is_rejected(minimal):
    _cite_instead_of_observe(minimal, 9, 11, "10")
    expect_invalid(minimal, "fabricated span")


# ---------------------------------------------------------------------- omissions


def _add_omission(trace: dict[str, Any], field: str = "x.flag", obs_field: str = "x.flag") -> None:
    trace["observations"].append(
        {"id": "obs_flag", "field": obs_field, "value": True, "evidence_ids": ["ev_1"]}
    )
    trace["steps"][1]["outputs"].append("obs_flag")
    trace["omissions"] = [
        {
            "id": "om_flag",
            "field": field,
            "observation_ids": ["obs_flag"],
            "condition": "value == true",
            "description": "The record raises a flag the agent never mentions.",
        }
    ]
    trace["steps"][2]["outputs"].append("om_flag")
    vd = trace["verdict"]
    vd["blockers"] = [{"code": "material_omission", "subject": "om_flag"}]


def test_material_omission_blocks_and_links_its_observations(minimal):
    _add_omission(minimal)
    t = build(minimal)
    assert [b.code for b in t.compute_blockers()] == [BlockerCode.MATERIAL_OMISSION]
    assert Edge("om_flag", "obs_flag", EdgeRelation.BASED_ON) in t.references()
    assert Edge("vd_1", "om_flag", EdgeRelation.BLOCKED_BY) in t.references()


def test_omission_blocker_cannot_be_left_out(minimal):
    _add_omission(minimal)
    minimal["verdict"]["blockers"] = []
    expect_invalid(minimal, "verdict misses blocker")


def test_omitted_field_must_not_be_claimed(minimal):
    _add_omission(minimal, field="x.amount", obs_field="x.amount")
    expect_invalid(minimal, "the agent does claim x.amount; it was not omitted")


def test_omission_observations_must_be_about_its_field(minimal):
    _add_omission(minimal, field="x.flag", obs_field="x.other")
    expect_invalid(minimal, "obs_flag is about x.other, not x.flag")


def test_one_omission_per_field(minimal):
    _add_omission(minimal)
    second = {**minimal["omissions"][0], "id": "om_flag2"}
    minimal["omissions"].append(second)
    minimal["steps"][2]["outputs"].append("om_flag2")
    minimal["verdict"]["blockers"].append({"code": "material_omission", "subject": "om_flag2"})
    expect_invalid(minimal, "field x.flag has more than one omission")


def test_omission_must_be_produced_by_a_step(minimal):
    _add_omission(minimal)
    minimal["steps"][2]["outputs"].remove("om_flag")
    expect_invalid(minimal, "om_flag must be output by exactly one step")


# ---------------------------------------------------------------------- usage of claims


def _make_claim_unsupported(trace: dict[str, Any]) -> None:
    trace["verifications"][0].update(
        status="unsupported", reason="citation_silent", observation_ids=[]
    )


def test_policy_cannot_use_unverified_agent_claim(minimal):
    _make_claim_unsupported(minimal)
    minimal["policy_results"][0]["claim_ids"] = ["clm_x"]
    expect_invalid(minimal, "pr_max_x relies on clm_x")


def test_policy_may_use_supported_agent_claim(minimal):
    minimal["policy_results"][0]["claim_ids"] = ["clm_x"]
    build(minimal)


def test_prediction_cannot_use_unverified_agent_claim(minimal):
    _make_claim_unsupported(minimal)
    minimal["prediction"] = {
        "id": "pred_1",
        "target": "x.event",
        "probability": 0.2,
        "model_name": "m",
        "model_version": "1",
        "input_claim_ids": ["clm_x"],
    }
    minimal["steps"][3]["outputs"].append("pred_1")
    expect_invalid(minimal, "pred_1 relies on clm_x")


def _add_income_conflict(trace: dict[str, Any], resolved: bool, chosen: str = "obs_x") -> None:
    trace["conflicts"] = [
        {
            "id": "cf_x",
            "kind": "value_mismatch",
            "fields": ["x.amount"],
            "claim_ids": ["clm_x", "obs_x"],
            "severity": 0.1,
            "description": "Test conflict.",
            "resolution": (
                {"method": "prefer_observation_v1", "chosen_claim_id": chosen, "rationale": "Test."}
                if resolved
                else None
            ),
        }
    ]
    trace["steps"][2]["outputs"].append("cf_x")


def test_conflict_resolution_cannot_choose_unverified_agent_claim(minimal):
    _make_claim_unsupported(minimal)
    _add_income_conflict(minimal, resolved=True, chosen="clm_x")
    expect_invalid(minimal, "cf_x relies on clm_x")


def test_conflict_claims_must_be_about_its_fields(minimal):
    _add_income_conflict(minimal, resolved=True)
    minimal["conflicts"][0]["fields"] = ["x.other"]
    expect_invalid(minimal, "claim clm_x is about x.amount")


def test_unresolved_conflict_blocks_approval(minimal):
    _add_income_conflict(minimal, resolved=False)
    expect_invalid(minimal, r"verdict misses blocker \('unresolved_conflict', 'cf_x'\)")
    minimal["verdict"]["blockers"] = [{"code": "unresolved_conflict", "subject": "cf_x"}]
    assert build(minimal).verdict.code is VerdictCode.ESCALATE_TO_HUMAN
    minimal["verdict"]["code"] = "allow"
    expect_invalid(minimal, "contradicts its own blockers", derive=False)


# ---------------------------------------------------------------------- policy


def test_rule_version_must_match_snapshot(minimal):
    minimal["policy_results"][0]["rule_version"] = "2.0.0"
    expect_invalid(minimal, "rule_version 2.0.0 != snapshot 1.0.0")


def test_effect_must_match_rule(minimal):
    r = minimal["policy_results"][0]
    r.update(status="fail", effect="escalate")
    expect_invalid(minimal, "effect escalate but rule rule_max_x prescribes deny")


def test_result_claims_must_cover_rule_field(minimal):
    minimal["observations"].append(
        {"id": "obs_y", "field": "x.other", "value": 1, "evidence_ids": ["ev_1"]}
    )
    minimal["steps"][1]["outputs"].append("obs_y")
    minimal["policy_results"][0]["claim_ids"] = ["obs_y"]
    expect_invalid(minimal, "uses obs_y about x.other, not rule field x.amount")


def test_every_rule_needs_exactly_one_result(minimal):
    minimal["policy_results"] = []
    minimal["steps"][3]["outputs"] = []
    minimal["verdict"]["rationale"]["text"] = "Supported [cv_x]."
    minimal["verdict"]["rationale"]["cited_ids"] = ["cv_x"]
    expect_invalid(minimal, "rule rule_max_x has 0 results")


def test_result_for_unknown_rule(minimal):
    minimal["policy_results"][0]["rule_id"] = "rule_ghost"
    expect_invalid(minimal, "pr_max_x --evaluates--> rule_ghost: unknown id")


def _fail_max_x(trace: dict[str, Any]) -> None:
    trace["observations"][0]["value"] = 500
    trace["policy_results"][0].update(status="fail", observed_value=500, effect="deny")


def test_a_hard_policy_deny_blocks_an_approval(minimal):
    _fail_max_x(minimal)
    expect_invalid(minimal, r"verdict misses blocker \('policy_deny', 'pr_max_x'\)")
    minimal["verdict"]["blockers"] = [{"code": "policy_deny", "subject": "pr_max_x"}]
    t = build(minimal)
    assert t.verdict.code is VerdictCode.BLOCK and not t.verdict.may_execute
    assert Edge("vd_1", "pr_max_x", EdgeRelation.BLOCKED_BY) in t.references()


@pytest.mark.parametrize("proposed", ["deny", "escalate_to_human"])
def test_a_proposal_that_agrees_with_a_policy_deny_is_not_blocked(minimal, proposed):
    _fail_max_x(minimal)
    minimal["proposal"]["proposed_decision"] = proposed
    minimal["verdict"]["proposed_decision"] = proposed
    t = build(minimal)
    assert t.verdict.blockers == ()
    assert [w.key for w in t.verdict.warnings] == [("policy_deny_agreed", "pr_max_x")]
    assert t.verdict.code is VerdictCode.ALLOW_WITH_WARNINGS
    assert Edge("vd_1", "pr_max_x", EdgeRelation.WARNED_BY) in t.references()
    # and a POLICY_DENY blocker there would be unfounded
    minimal["verdict"]["blockers"] = [{"code": "policy_deny", "subject": "pr_max_x"}]
    expect_invalid(minimal, "verdict lists unfounded blocker")


# ---------------------------------------------------------------------- audit steps


def test_step_orders_must_be_unique(minimal):
    minimal["steps"][1]["order"] = 1
    expect_invalid(minimal, "audit step orders must be unique")


def test_steps_may_only_reference_earlier_steps(minimal):
    minimal["steps"][0]["inputs"].append("step_2")
    expect_invalid(minimal, "step_1 references step_2, which is not an earlier step")


def test_steps_cannot_output_agent_nodes(minimal):
    minimal["steps"][2]["outputs"].append("clm_x")
    expect_invalid(minimal, "steps produce findings, not 'clm'")


def test_every_finding_is_produced_by_exactly_one_step(minimal):
    minimal["steps"][2]["outputs"] = []
    expect_invalid(minimal, "cv_x must be output by exactly one step, got 0")
    minimal["steps"][2]["outputs"] = ["cv_x"]
    minimal["steps"][3]["outputs"].append("cv_x")
    expect_invalid(minimal, "cv_x must be output by exactly one step, got 2")


def test_exactly_one_decide_step(minimal):
    minimal["steps"][4]["kind"] = "assess_confidence"
    expect_invalid(minimal, "expected exactly 1 decide step, found 0")


def test_decide_step_is_last(minimal):
    minimal["steps"][4]["order"] = 0
    minimal["steps"][4]["inputs"] = []
    expect_invalid(minimal, "the decide step must be the last step")


def test_decide_step_outputs_the_verdict(minimal):
    minimal["steps"][4]["outputs"] = []
    minimal["steps"][3]["outputs"].append("vd_1")
    expect_invalid(minimal, "the decide step must output the verdict")


# ---------------------------------------------------------------------- verdict vs graph


def test_verdict_must_judge_the_embedded_proposal(minimal):
    minimal["verdict"]["proposal_id"] = "prop_other"
    expect_invalid(minimal, "verdict judges prop_other")


def test_verdict_must_copy_the_proposed_decision(minimal):
    minimal["verdict"]["proposed_decision"] = "escalate_to_human"
    expect_invalid(minimal, "verdict.proposed_decision does not match")


def test_verdict_cannot_invent_blockers(minimal):
    minimal["verdict"]["blockers"] = [{"code": "unresolved_conflict", "subject": "pr_max_x"}]
    expect_invalid(minimal, "verdict lists unfounded blocker")


def test_verdict_cannot_hide_blockers(example):
    example["verdict"]["blockers"] = [
        b for b in example["verdict"]["blockers"] if b["subject"] != "cf_budget"
    ]
    expect_invalid(example, "verdict misses blocker \\('unresolved_conflict', 'cf_budget'\\)")


def test_example_cannot_be_flipped_to_allow(example):
    example["verdict"]["code"] = "allow"
    expect_invalid(example, "contradicts its own blockers", derive=False)


def test_verdict_cannot_hide_warnings(example):
    example["verdict"]["warnings"] = []
    example["verdict"]["code"] = "escalate_to_human"
    expect_invalid(
        example, r"verdict misses warning \('claim_unsupported', 'cv_support_tier'\)", derive=False
    )


def test_verdict_cannot_invent_warnings(minimal):
    minimal["verdict"]["warnings"] = [{"code": "claim_unsupported", "subject": "cv_x"}]
    minimal["verdict"]["code"] = "allow_with_warnings"
    expect_invalid(minimal, "verdict lists unfounded warning", derive=False)


def test_contradicted_claim_blocks_approval(minimal):
    minimal["verifications"][0]["status"] = "contradicted"
    minimal["verdict"]["blockers"] = [{"code": "claim_contradicted", "subject": "cv_x"}]
    t = build(minimal)
    assert t.verdict.code is VerdictCode.ESCALATE_TO_HUMAN
    assert t.verdict.blockers[0].level.value == "escalate"


def test_run_cannot_finish_before_it_starts(minimal):
    minimal["run"]["finished_at"] = "2026-11-03T09:59:59Z"
    expect_invalid(minimal, "run finished before it started")


def test_verification_of_unknown_claim_is_a_dangling_reference(minimal):
    extra = copy.deepcopy(minimal["verifications"][0])
    extra.update(id="cv_ghost", claim_id="clm_ghost")
    minimal["verifications"].append(extra)
    minimal["steps"][2]["outputs"].append("cv_ghost")
    expect_invalid(minimal, "cv_ghost --verifies--> clm_ghost: unknown id")


def test_verification_against_unknown_observation_is_a_dangling_reference(minimal):
    minimal["verifications"][0]["observation_ids"] = ["obs_ghost"]
    expect_invalid(minimal, "cv_x --compared_with--> obs_ghost: unknown id")
