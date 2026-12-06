"""Trace invariants added with the policy engine: one breaking test per rule.

Policy results must fit their rule's kind and list exactly the evidence their claims rest
on; forbidden-rule results are recomputed; conflict members must be usable; an agent
claim that loses a resolved conflict blocks; the missing-information ranking is
recomputed from the findings.
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from core.contracts import BlockerCode, EdgeRelation
from tests.contracts.builders import build, expect_invalid

# ---------------------------------------------------------------------- helpers


def escalate_with(trace: dict[str, Any], *blockers: tuple[str, str]) -> None:
    """List the blockers; ``seal`` derives the verdict code from them."""
    trace["verdict"]["blockers"] = [{"code": c, "subject": s} for c, s in blockers]


def replace_rule(trace: dict[str, Any], **rule: Any) -> None:
    base = {k: trace["policy_rules"][0][k] for k in ("id", "version", "description")}
    trace["policy_rules"] = [
        {**base, "severity": "hard", "on_fail": "escalate", "on_missing": "escalate", **rule}
    ]


def result(trace: dict[str, Any]) -> dict[str, Any]:
    return trace["policy_results"][0]


def not_evaluable(trace: dict[str, Any]) -> None:
    result(trace).update(
        status="not_evaluable",
        claim_ids=[],
        evidence_ids=[],
        observed_value=None,
        effect="escalate",
    )


# ---------------------------------------------------------------------- what results rest on


def test_result_lists_exactly_the_evidence_its_claims_rest_on(minimal):
    result(minimal)["evidence_ids"] = []
    expect_invalid(
        minimal, r"evidence_ids must be the evidence its claims rest on, sorted: \['ev_1'\]"
    )


def test_supported_agent_claim_rests_on_what_its_verification_compared(minimal):
    # clm_x was verified against obs_x, which was read from ev_1
    result(minimal)["claim_ids"] = ["clm_x"]
    t = build(minimal)
    assert t.policy_results[0].evidence_ids == ("ev_1",)
    assert ("pr_max_x", "ev_1", EdgeRelation.RESTS_ON) in t.references()


def test_evaluated_field_rule_must_cite_claims(minimal):
    result(minimal).update(claim_ids=[], evidence_ids=[])
    expect_invalid(minimal, "an evaluated rule must cite the claims it was evaluated on")


def test_field_rule_judges_claims_not_actions(minimal):
    result(minimal)["subject_ids"] = ["prop_p1"]
    expect_invalid(minimal, "a threshold rule judges claims")


def test_snapshot_cannot_repeat_a_rule(minimal):
    minimal["policy_rules"].append(dict(minimal["policy_rules"][0]))
    expect_invalid(minimal, "the policy snapshot lists a rule id twice")


# ---------------------------------------------------------------------- required evidence


def test_required_evidence_passes_by_citing_the_claims(minimal):
    replace_rule(minimal, kind="required_evidence", field="x.amount")
    build(minimal)


def test_required_evidence_fails_without_claims(minimal):
    replace_rule(minimal, kind="required_evidence", field="x.amount")
    result(minimal).update(status="fail", effect="escalate")
    expect_invalid(minimal, "passes exactly when it cites claims")
    result(minimal).update(claim_ids=[], evidence_ids=[], observed_value=None)
    escalate_with(minimal, ("policy_escalate", "pr_max_x"))
    build(minimal)


def test_required_evidence_is_never_not_evaluable(minimal):
    replace_rule(minimal, kind="required_evidence", field="x.amount")
    not_evaluable(minimal)
    escalate_with(minimal, ("policy_not_evaluable", "pr_max_x"))
    expect_invalid(minimal, "a required-evidence rule always passes or fails")


# ---------------------------------------------------------------------- forbidden


def forbid_tool(trace: dict[str, Any]) -> None:
    replace_rule(trace, kind="forbidden", tools=["pay.run"], on_fail="deny")
    result(trace).update(
        status="pass", claim_ids=[], evidence_ids=[], observed_value=None, subject_ids=["prop_p1"]
    )


def call_tool(trace: dict[str, Any], tool: str) -> None:
    trace["proposal"]["tool_calls"] = [
        {"id": "tc_1", "tool": tool, "called_at": trace["run"]["started_at"], "status": "ok"}
    ]


def test_forbidden_rule_passes_when_nothing_forbidden_is_found(minimal):
    forbid_tool(minimal)
    t = build(minimal)
    assert ("pr_max_x", "prop_p1", EdgeRelation.JUDGED) in t.references()


def test_forbidden_rule_result_is_recomputed(minimal):
    forbid_tool(minimal)
    call_tool(minimal, "pay.run")
    expect_invalid(minimal, "forbidden rule rule_max_x must be fail")
    expect_invalid(minimal, r"must judge exactly \['prop_p1', 'tc_1'\]")
    result(minimal).update(status="fail", effect="deny", subject_ids=["prop_p1", "tc_1"])
    escalate_with(minimal, ("policy_deny", "pr_max_x"))
    build(minimal)


def test_forbidden_rule_must_judge_the_proposal(minimal):
    forbid_tool(minimal)
    result(minimal)["subject_ids"] = []
    expect_invalid(minimal, r"must judge exactly \['prop_p1'\]")


def test_forbidden_rule_judges_actions_not_claims(minimal):
    forbid_tool(minimal)
    result(minimal).update(claim_ids=["obs_x"], evidence_ids=["ev_1"])
    expect_invalid(minimal, "a forbidden rule judges actions, not claims")


def test_forbidden_decision_and_source_type(minimal):
    replace_rule(
        minimal, kind="forbidden", decisions=["approve"], source_types=["record"], on_fail="deny"
    )
    result(minimal).update(
        status="fail",
        effect="deny",
        claim_ids=[],
        evidence_ids=[],
        observed_value=None,
        subject_ids=["prop_p1", "src_1"],
    )
    escalate_with(minimal, ("policy_deny", "pr_max_x"))
    build(minimal)


# ---------------------------------------------------------------------- conflicts


def weighed_conflict(trace: dict[str, Any], *, top: str, other: str, resolved: bool) -> None:
    w_top, w_other = math.log(19), 0.0  # shares 0.95 / 0.05
    s_top = math.exp(w_top) / (math.exp(w_top) + 1)
    trace["conflicts"] = [
        {
            "id": "cf_x",
            "kind": "value_mismatch",
            "fields": ["x.amount"],
            "claim_ids": [top, other],
            "severity": 1.0,
            "description": "Test conflict.",
            "sides": [
                {"claim_ids": [top], "value": 10, "weight": w_top, "share": s_top},
                {"claim_ids": [other], "value": 12, "weight": w_other, "share": 1 - s_top},
            ],
            "min_margin": 0.5 if resolved else 0.95,
            "resolution": (
                {"method": "reliability_vote_v1", "chosen_claim_id": top, "rationale": "Test."}
                if resolved
                else None
            ),
        }
    ]
    trace["steps"][2]["outputs"].append("cf_x")


def test_every_conflict_member_must_be_usable(minimal):
    minimal["verifications"][0].update(
        status="unsupported", reason="citation_silent", observation_ids=[]
    )
    weighed_conflict(minimal, top="obs_x", other="clm_x", resolved=False)
    expect_invalid(minimal, "cf_x relies on clm_x")


def test_an_agent_claim_that_loses_a_resolved_conflict_blocks(minimal):
    weighed_conflict(minimal, top="obs_x", other="clm_x", resolved=True)
    expect_invalid(minimal, r"verdict misses blocker \('claim_outweighed', 'cf_x'\)")
    escalate_with(minimal, ("claim_outweighed", "cf_x"))
    t = build(minimal)
    assert t.conflicts[0].rejected_claim_ids == ("clm_x",)
    assert ("vd_1", "cf_x", EdgeRelation.BLOCKED_BY) in t.references()


def test_an_observation_losing_a_resolved_conflict_does_not_block(minimal):
    minimal["observations"].append(
        {"id": "obs_y", "field": "x.amount", "value": 12, "evidence_ids": ["ev_1"]}
    )
    minimal["steps"][1]["outputs"].append("obs_y")
    weighed_conflict(minimal, top="obs_x", other="obs_y", resolved=True)
    t = build(minimal)
    assert not any(b.code is BlockerCode.CLAIM_OUTWEIGHED for b in t.verdict.blockers)


# ---------------------------------------------------------------------- missing information


def MI(mid: str, field: str = "x.amount", **kw: Any) -> dict[str, Any]:
    return {
        "id": mid,
        "field": field,
        "reason": "absent",
        "required_by": ["rule_max_x"],
        "impact": "blocking",
        "description": "Test.",
        "rank": 1,
        "would_clear": [mid, "pr_max_x"],
        "unblocks": True,
        **kw,
    }


@pytest.fixture
def missing(minimal) -> dict[str, Any]:
    """The rule could not be evaluated, and one missing item would clear both blockers."""
    not_evaluable(minimal)
    minimal["missing_info"] = [MI("mi_x")]
    minimal["steps"][3]["outputs"].append("mi_x")
    escalate_with(minimal, ("policy_not_evaluable", "pr_max_x"), ("blocking_missing_info", "mi_x"))
    return minimal


def test_ranked_missing_info_validates(missing):
    t = build(missing)
    assert t.missing_info[0].unblocks
    assert ("mi_x", "pr_max_x", EdgeRelation.WOULD_CLEAR) in t.references()


def test_would_clear_is_recomputed(missing):
    missing["missing_info"][0]["would_clear"] = ["mi_x"]
    expect_invalid(missing, r"would clear \['mi_x', 'pr_max_x'\], not \['mi_x'\]")


def test_unblocks_is_recomputed(missing):
    missing["missing_info"][0]["unblocks"] = False
    expect_invalid(missing, "unblocks must be True")


def test_an_item_does_not_unblock_while_another_blocker_remains(missing):
    missing["verdict"]["blockers"].append({"code": "unresolved_reference", "subject": "ev_ghost"})
    missing["unresolved_refs"] = ["ev_ghost"]
    missing["proposal"]["evidence_refs"].append("ev_ghost")
    expect_invalid(missing, "unblocks must be False")
    missing["missing_info"][0]["unblocks"] = False
    build(missing)


def test_ranks_run_from_one(missing):
    missing["missing_info"][0]["rank"] = 2
    expect_invalid(missing, "missing info must be listed by rank 1..n")


def test_one_item_per_field(missing):
    missing["missing_info"].append(MI("mi_y", rank=2, would_clear=["mi_y", "pr_max_x"]))
    missing["steps"][3]["outputs"].append("mi_y")
    missing["verdict"]["blockers"].append({"code": "blocking_missing_info", "subject": "mi_y"})
    expect_invalid(missing, "field x.amount is listed as missing more than once")


def test_items_must_be_in_ranking_order(missing):
    # a degrading item that clears nothing, ranked above the item that unblocks
    weak = MI(
        "mi_w",
        field="a.weak",
        required_by=[],
        impact="degrading",
        rank=1,
        would_clear=[],
        unblocks=False,
    )
    missing["missing_info"][0]["rank"] = 2
    missing["missing_info"].insert(0, weak)
    missing["steps"][3]["outputs"].append("mi_w")
    missing["missing_info"][1]["unblocks"] = True
    expect_invalid(missing, "missing info is not in ranking order")
    missing["missing_info"] = [{**missing["missing_info"][1], "rank": 1}, {**weak, "rank": 2}]
    build(missing)


def test_missing_info_cannot_name_an_unknown_rule(missing):
    missing["missing_info"][0]["required_by"] = ["rule_ghost"]
    expect_invalid(missing, "mi_x --required_by--> rule_ghost: unknown id")


def test_claim_evidence_of_an_unknown_claim_is_empty():
    """A result citing a claim that isn't in the trace gets a reference error elsewhere;
    computing its evidence must not crash first."""
    from core.contracts import claim_evidence

    assert claim_evidence("clm_ghost", {}, {}) == ()


def test_claim_evidence_visits_a_shared_observation_once():
    """A claim compared with a derived observation and with one of its inputs reaches that
    input twice; its evidence is listed once."""
    from core.contracts import Claim, ClaimVerification, claim_evidence

    a = Claim(id="obs_a", field="x.a", value=1, evidence_ids=("ev_a",))
    b = Claim(id="obs_b", field="x.b", value=2, evidence_ids=("ev_b",))
    d = Claim(
        id="obs_d", field="x.d", value=3, derived_from=("obs_a", "obs_b"), derivation="sum_v1"
    )
    c = Claim(id="clm_d", field="x.d", value=3, evidence_ids=("ev_a",))
    v = ClaimVerification(
        id="cv_d",
        claim_id="clm_d",
        status="supported",
        layer="deterministic",
        observation_ids=("obs_d", "obs_a"),
        checked_evidence_ids=("ev_a",),
        method="field_map_match",
        method_version="1.0.0",
        explanation="Agrees.",
    )
    claims = {x.id: x for x in (a, b, d, c)}
    assert claim_evidence("clm_d", claims, {"clm_d": v}) == ("ev_a", "ev_b")
