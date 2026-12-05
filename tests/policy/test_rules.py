"""Each rule kind on its own: PASS, FAIL and NOT_EVALUABLE, with what the result rests on."""

from __future__ import annotations

from typing import Any

import pytest

from core.conflicts.detect import detect_conflicts
from core.contracts import (
    Decision,
    ForbiddenRule,
    HumanApprovalRule,
    PolicyStatus,
    RequiredEvidenceRule,
    RuleEffect,
    SourceRequirementRule,
    ThresholdRule,
)
from core.policy.evaluate import (
    check_human_approval,
    check_threshold,
    evaluate_policy,
    evaluate_rule,
    worlds,
)
from tests.policy.builders import HASH, REGISTRY, Case

COMMON: dict[str, Any] = {"version": "1", "description": "d", "severity": "hard"}


def threshold(op: str = "le", operand: Any = 1000, **kw: Any) -> ThresholdRule:
    return ThresholdRule(
        id="rule_t",
        field="x.amount",
        operator=op,
        operand=operand,
        on_fail="deny",
        **{**COMMON, **kw},
    )


def evaluate(rule, case: Case, *, conflicts=None):
    usable = case.usable()
    if conflicts is None:
        conflicts = detect_conflicts(
            usable,
            pack=None,
            registry=REGISTRY,
            min_margin=0.5,
            decisive_fields=(),
            proposal_hash=HASH,
        )
    return evaluate_rule(
        rule,
        proposal=case.proposal(),
        sources=tuple(case.sources.values()),
        usable=usable,
        conflicts=conflicts,
        proposal_hash=HASH,
    )


def amount(*values: float, unit: str | None = "EUR") -> Case:
    """One observation per value, each from its own receipt."""
    case = Case()
    for i, v in enumerate(values):
        case.obs(f"obs_{i}", "x.amount", v, source=f"src_r{i}", stype="receipt", unit=unit)
    return case


# ---------------------------------------------------------------------- threshold


def test_threshold_passes_on_the_auditors_reading():
    r = evaluate(threshold(), amount(430.5))
    assert (r.status, r.effect, r.observed_value) == (PolicyStatus.PASS, None, 430.5)
    assert (r.claim_ids, r.evidence_ids) == (("obs_0",), ("ev_0",))
    assert r.explanation == "x.amount le 1000 holds for 430.5 EUR."


def test_threshold_fails_with_its_on_fail_effect():
    r = evaluate(threshold(), amount(2500.0))
    assert (r.status, r.effect) == (PolicyStatus.FAIL, RuleEffect.DENY)
    assert "does not hold" in r.explanation


def test_threshold_on_an_absent_field_is_not_evaluable_with_its_on_missing_effect():
    r = evaluate(threshold(on_missing="flag"), Case())
    assert (r.status, r.effect, r.claim_ids) == (PolicyStatus.NOT_EVALUABLE, RuleEffect.FLAG, ())
    assert r.explanation == "x.amount has no usable value."


def test_threshold_never_reads_an_unverified_agent_claim():
    case = Case()
    case.agent("clm_x", "x.amount", 10.0, status="unsupported")
    assert evaluate(threshold(), case).status is PolicyStatus.NOT_EVALUABLE


def test_threshold_reads_a_supported_agent_claim_where_the_auditor_has_no_reading():
    case = Case()
    case.agent("clm_x", "x.amount", 10.0, quoted_from=("src_r", "receipt"))
    r = evaluate(threshold(), case)
    assert (r.status, r.claim_ids, r.evidence_ids) == (PolicyStatus.PASS, ("clm_x",), ("ev_q_x",))


def test_threshold_prefers_the_auditors_reading_over_the_agents_copy():
    case = amount(430.5)
    case.agent("clm_x", "x.amount", 430.5, checked_against="obs_0")
    assert evaluate(threshold(), case).claim_ids == ("obs_0",)


@pytest.mark.parametrize(
    ("unit", "status"),
    [
        ("EUR", PolicyStatus.PASS),
        ("USD", PolicyStatus.NOT_EVALUABLE),
        (None, PolicyStatus.NOT_EVALUABLE),
    ],
)
def test_threshold_with_a_unit_never_converts(unit, status):
    r = evaluate(threshold(unit="EUR"), amount(430.5, unit=unit))
    assert r.status is status


def test_threshold_on_a_non_number_is_not_evaluable():
    case = Case()
    case.obs("obs_0", "x.amount", "n/a")
    assert evaluate(threshold(), case).status is PolicyStatus.NOT_EVALUABLE


def test_threshold_values_straddling_the_limit_are_not_evaluable():
    # two readings that agree within tolerance can still sit on both sides of a limit
    r = evaluate(threshold(operand=430.5), amount(430.5, 430.501), conflicts=())
    assert r.status is PolicyStatus.NOT_EVALUABLE
    assert r.observed_value is None
    assert r.claim_ids == ("obs_0", "obs_1")


@pytest.mark.parametrize(
    ("op", "operand", "value", "expected"),
    [
        ("lt", 5, 4, True),
        ("lt", 5, 5, False),
        ("le", 5, 5, True),
        ("gt", 5, 6, True),
        ("ge", 5, 5, True),
        ("ge", 5, 4, False),
        ("eq", True, True, True),
        ("eq", True, 1, False),  # True is not the number 1
        ("eq", 1, True, False),
        ("ne", "EUR", "USD", True),
        ("in", ("a", "b"), "b", True),
        ("in", (1, 2), True, False),
        ("not_in", ("a", "b"), "c", True),
        ("not_in", ("a", "b"), "a", False),
    ],
)
def test_threshold_operators(op, operand, value, expected):
    case = Case()
    claim = case.obs("obs_0", "x.amount", value)
    rule = threshold(op=op, operand=operand)
    assert check_threshold(rule, claim) is expected


def test_numeric_operator_on_a_boolean_value_is_not_comparable():
    case = Case()
    claim = case.obs("obs_0", "x.amount", True)
    assert check_threshold(threshold(op="ge", operand=0), claim) is None


# ---------------------------------------------------------------------- conflicts and worlds


def test_a_resolved_conflict_evaluates_the_winning_side_only():
    case = Case()
    case.obs("obs_r", "x.amount", 2500.0, source="src_r", stype="receipt")
    case.obs("obs_a", "x.amount", 400.0, source="src_a", stype="api")  # odds 19 vs 4
    r = evaluate(threshold(), case)
    assert (r.status, r.claim_ids) == (PolicyStatus.PASS, ("obs_a",))


def test_an_unresolved_conflict_that_does_not_matter_still_passes():
    case = Case()
    case.obs("obs_r", "x.amount", 430.5, source="src_r", stype="receipt")
    case.obs("obs_d", "x.amount", 400.0, source="src_d", stype="db")  # unresolved
    r = evaluate(threshold(), case)
    assert r.status is PolicyStatus.PASS
    assert set(r.claim_ids) == {"obs_r", "obs_d"}
    assert "across 2 conflicting readings" in r.explanation


def test_an_unresolved_conflict_that_matters_is_not_evaluable():
    case = Case()
    case.obs("obs_r", "x.amount", 2500.0, source="src_r", stype="receipt")
    case.obs("obs_d", "x.amount", 400.0, source="src_d", stype="db")
    r = evaluate(threshold(), case)
    assert (r.status, r.effect) == (PolicyStatus.NOT_EVALUABLE, RuleEffect.ESCALATE)


def test_worlds():
    case = Case()
    assert worlds("x.amount", case.usable(), ()) == []
    case.obs("obs_r", "x.amount", 2500.0, source="src_r", stype="receipt")
    case.obs("obs_d", "x.amount", 400.0, source="src_d", stype="db")
    usable = case.usable()
    assert [[c.id for c in w] for w in worlds("x.amount", usable, ())] == [["obs_d", "obs_r"]]
    conflicts = detect_conflicts(
        usable, pack=None, registry=REGISTRY, min_margin=0.5, decisive_fields=(), proposal_hash=HASH
    )
    assert [[c.id for c in w] for w in worlds("x.amount", usable, conflicts)] == [
        ["obs_d"],
        ["obs_r"],
    ]


# ---------------------------------------------------------------------- required evidence

REQUIRED = RequiredEvidenceRule(id="rule_e", field="x.amount", on_fail="escalate", **COMMON)


def test_required_evidence_passes_when_established():
    r = evaluate(REQUIRED, amount(430.5))
    assert (r.status, r.claim_ids, r.effect) == (PolicyStatus.PASS, ("obs_0",), None)


def test_required_evidence_fails_when_absent():
    r = evaluate(REQUIRED, Case())
    assert (r.status, r.effect, r.claim_ids) == (PolicyStatus.FAIL, RuleEffect.ESCALATE, ())
    assert r.explanation == "x.amount is required but is established by no claim at all."


def test_required_evidence_fails_when_only_asserted():
    case = Case()
    case.agent("clm_x", "x.amount", 10.0, status="unsupported")
    r = evaluate(REQUIRED, case)
    assert r.status is PolicyStatus.FAIL
    assert "only by unverified agent claims" in r.explanation


def test_required_evidence_passes_even_when_the_readings_disagree():
    case = Case()
    case.obs("obs_r", "x.amount", 2500.0, source="src_r", stype="receipt")
    case.obs("obs_d", "x.amount", 400.0, source="src_d", stype="db")
    assert evaluate(REQUIRED, case).status is PolicyStatus.PASS


# ---------------------------------------------------------------------- forbidden


def forbidden(**kw: Any) -> ForbiddenRule:
    return ForbiddenRule(id="rule_f", **{**COMMON, "on_fail": "deny", **kw})


def test_forbidden_passes_and_judges_the_proposal():
    r = evaluate(forbidden(tools=["pay.run"]), Case())
    assert (r.status, r.subject_ids, r.claim_ids) == (PolicyStatus.PASS, ("prop_t",), ())
    assert r.explanation == "No forbidden tool, tool output or decision was found."


def test_forbidden_tool_reported_by_the_agent():
    case = Case()
    case.tool("tc_1", "pay.run")
    case.tool("tc_2", "fx.convert")
    r = evaluate(forbidden(tools=["pay.run"]), case)
    assert (r.status, r.effect, r.subject_ids) == (
        PolicyStatus.FAIL,
        RuleEffect.DENY,
        ("prop_t", "tc_1"),
    )


def test_forbidden_tool_output_in_the_case_file_even_if_the_agent_does_not_report_it():
    case = Case()
    case.source("src_pay", "tool.pay.run")
    r = evaluate(forbidden(source_types=["tool.pay.run"]), case)
    assert (r.status, r.subject_ids) == (PolicyStatus.FAIL, ("prop_t", "src_pay"))


def test_forbidden_decision():
    case = Case(decision=Decision.DENY)
    rule = forbidden(decisions=["deny"], on_fail="escalate")
    r = evaluate(rule, case)
    assert (r.status, r.effect, r.subject_ids) == (
        PolicyStatus.FAIL,
        RuleEffect.ESCALATE,
        ("prop_t",),
    )
    assert evaluate(rule, Case()).status is PolicyStatus.PASS


# ---------------------------------------------------------------------- human approval


def approval(**kw: Any) -> HumanApprovalRule:
    return HumanApprovalRule(
        id="rule_h", field="x.amount", above=1000, on_fail="escalate", **{**COMMON, **kw}
    )


@pytest.mark.parametrize(
    ("value", "status"),
    [(999.99, PolicyStatus.PASS), (1000.0, PolicyStatus.PASS), (1000.01, PolicyStatus.FAIL)],
)
def test_human_approval_above_the_limit_escalates(value, status):
    r = evaluate(approval(), amount(value))
    assert r.status is status
    assert r.effect is (RuleEffect.ESCALATE if status is PolicyStatus.FAIL else None)


def test_human_approval_with_a_unit():
    assert evaluate(approval(unit="EUR"), amount(5000.0, unit="USD")).status is (
        PolicyStatus.NOT_EVALUABLE
    )
    assert "a human must decide" in evaluate(approval(unit="EUR"), amount(5.0)).explanation


def test_human_approval_on_a_non_number_is_not_comparable():
    case = Case()
    claim = case.obs("obs_0", "x.amount", "lots")
    assert check_human_approval(approval(), claim) is None


# ---------------------------------------------------------------------- source requirement


def source_req(**kw: Any) -> SourceRequirementRule:
    return SourceRequirementRule(
        id="rule_s", field="x.amount", on_fail="escalate", **{**COMMON, **kw}
    )


def test_source_requirement_by_type():
    case = Case()
    case.obs("obs_d", "x.amount", 400.0, source="src_d", stype="db")
    rule = source_req(source_types=["receipt"])
    r = evaluate(rule, case)
    assert (r.status, r.effect) == (PolicyStatus.FAIL, RuleEffect.ESCALATE)
    assert r.explanation == (
        "x.amount is read from 0 distinct source(s) of type receipt; 1 required."
    )
    case.obs("obs_r", "x.amount", 400.0, source="src_r", stype="receipt")
    assert evaluate(rule, case).status is PolicyStatus.PASS


def test_source_requirement_by_count():
    rule = source_req(min_sources=2)
    assert evaluate(rule, amount(400.0)).status is PolicyStatus.FAIL
    assert evaluate(rule, amount(400.0, 400.0)).status is PolicyStatus.PASS


def test_source_requirement_counts_a_source_once():
    case = Case()
    case.obs("obs_a", "x.amount", 400.0, source="src_r", stype="receipt")
    case.obs("obs_b", "x.amount", 400.0, source="src_r", stype="receipt")
    assert evaluate(source_req(min_sources=2), case).status is PolicyStatus.FAIL


def test_disagreeing_sources_do_not_corroborate_each_other():
    case = Case()
    case.obs("obs_r", "x.amount", 2500.0, source="src_r", stype="receipt")
    case.obs("obs_d", "x.amount", 400.0, source="src_d", stype="db")
    r = evaluate(source_req(min_sources=2), case)
    assert r.status is PolicyStatus.FAIL  # one source in each reading
    assert "from 1, 1 distinct source(s) across 2 conflicting readings" in r.explanation


def test_source_requirement_on_an_absent_field_is_not_evaluable():
    r = evaluate(source_req(source_types=["receipt"]), Case())
    assert r.status is PolicyStatus.NOT_EVALUABLE


# ---------------------------------------------------------------------- the snapshot


def test_every_rule_gets_one_result_in_snapshot_order():
    rules = (threshold(), REQUIRED, forbidden(tools=["pay.run"]), approval())
    case = amount(430.5)
    results = evaluate_policy(
        rules,
        proposal=case.proposal(),
        sources=tuple(case.sources.values()),
        usable=case.usable(),
        conflicts=(),
        proposal_hash=HASH,
    )
    assert [r.rule_id for r in results] == ["rule_t", "rule_e", "rule_f", "rule_h"]
    assert len({r.id for r in results}) == 4
