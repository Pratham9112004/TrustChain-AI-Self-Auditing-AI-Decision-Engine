"""Missing information: what is missing, why, and the ranking by verdict impact."""

from __future__ import annotations

from typing import Any

from core.conflicts.detect import detect_conflicts
from core.contracts import (
    MissingImpact,
    MissingReason,
    RequiredEvidenceRule,
    SourceRequirementRule,
    ThresholdRule,
)
from core.policy.evaluate import evaluate_policy
from core.policy.missing import REASON_PRIORITY, missing_information, missing_roots
from core.verification.pack import VerificationPack
from tests.policy.builders import HASH, REGISTRY, Case

PACK = VerificationPack.from_mapping(
    {
        "pack": "t",
        "task_kinds": ["demo"],
        "fields": {
            "a.income": {"type": "number"},
            "a.debt": {"type": "number"},
            "a.ratio": {"type": "number"},
            "a.score": {"type": "number"},
            "a.name": {"type": "entity"},
        },
        "sources": {
            "paystub": {"text": [{"field": "a.income", "pattern": "^Pay: (?P<value>.+)$"}]},
            "bureau": {"json": {"/score": "a.score", "/debt": "a.debt"}},
        },
        "derivations": {
            "ratio_v1": {"op": "quotient", "inputs": ["a.debt", "a.income"], "output": "a.ratio"}
        },
    }
)
COMMON: dict[str, Any] = {"version": "1", "description": "d", "severity": "hard"}

INCOME_REQUIRED = RequiredEvidenceRule(
    id="rule_income", field="a.income", on_fail="escalate", **COMMON
)
MAX_RATIO = ThresholdRule(
    id="rule_ratio", field="a.ratio", operator="le", operand=0.43, on_fail="deny", **COMMON
)
MIN_SCORE = ThresholdRule(
    id="rule_score", field="a.score", operator="ge", operand=620, on_fail="deny", **COMMON
)
NAME_TWICE = SourceRequirementRule(
    id="rule_name",
    field="a.name",
    min_sources=2,
    version="1",
    description="d",
    severity="soft",
    on_fail="flag",
    on_missing="flag",
)
LOAN_RULES = (INCOME_REQUIRED, MAX_RATIO, MIN_SCORE, NAME_TWICE)


def audit(case: Case, rules=LOAN_RULES, pack=PACK):
    usable = case.usable()
    conflicts = detect_conflicts(
        usable, pack=pack, registry=REGISTRY, min_margin=0.5, decisive_fields=(), proposal_hash=HASH
    )
    results = evaluate_policy(
        rules,
        proposal=case.proposal(),
        sources=tuple(case.sources.values()),
        usable=usable,
        conflicts=conflicts,
        proposal_hash=HASH,
    )
    items = missing_information(
        rules,
        results,
        usable=usable,
        conflicts=conflicts,
        verifications=case.verifications,
        omissions=(),
        unresolved_refs=(),
        pack=pack,
        proposal_hash=HASH,
        proposed_decision=case.decision,
    )
    return {r.rule_id: r for r in results}, items


def full_file() -> Case:
    case = Case()
    case.obs("obs_inc", "a.income", 5000.0, source="src_pay", stype="paystub")
    case.obs("obs_debt", "a.debt", 1500.0, source="src_bur", stype="bureau")
    case.derived("obs_ratio", "a.ratio", 0.3, ["obs_debt", "obs_inc"])
    case.obs("obs_score", "a.score", 700, source="src_bur", stype="bureau")
    case.obs("obs_n1", "a.name", "J. Doe", source="src_pay", stype="paystub")
    case.obs("obs_n2", "a.name", "J. Doe", source="src_bur", stype="bureau")
    return case


def thin_file() -> Case:
    """Only the bureau's debt figure: no paystub, no score, one source for the name."""
    case = Case()
    case.obs("obs_debt", "a.debt", 1500.0, source="src_bur", stype="bureau")
    case.obs("obs_n1", "a.name", "J. Doe", source="src_bur", stype="bureau")
    return case


# ---------------------------------------------------------------------- what is missing


def test_nothing_is_missing_from_a_complete_file():
    results, items = audit(full_file())
    assert {r.status.value for r in results.values()} == {"pass"}
    assert items == ()


def test_a_derived_field_is_traced_to_the_input_that_is_missing():
    """The ratio can't be computed without the income: ask for the income, not the ratio."""
    _, items = audit(thin_file())
    income = next(m for m in items if m.field == "a.income")
    assert income.reason is MissingReason.ABSENT
    assert income.required_by == ("rule_income", "rule_ratio")
    assert "a.ratio" not in {m.field for m in items}


def test_missing_roots_directly():
    usable = thin_file().usable()
    assert missing_roots("a.ratio", usable, (), PACK) == {"a.income": MissingReason.ABSENT}
    assert missing_roots("a.debt", usable, (), PACK) == {}
    assert missing_roots("a.ratio", Case().usable(), (), PACK) == {
        "a.debt": MissingReason.ABSENT,
        "a.income": MissingReason.ABSENT,
    }
    # without a pack there is no derivation to follow
    assert missing_roots("a.ratio", usable, (), None) == {"a.ratio": MissingReason.ABSENT}


def test_a_derived_field_whose_inputs_are_all_known_is_itself_missing():
    case = full_file()
    case.observations = [o for o in case.observations if o.id != "obs_ratio"]  # e.g. x / 0
    assert missing_roots("a.ratio", case.usable(), (), PACK) == {"a.ratio": MissingReason.ABSENT}


def test_an_unverified_agent_claim_makes_the_field_unverified():
    case = thin_file()
    case.agent("clm_inc", "a.income", 5000.0, status="unsupported")
    _, items = audit(case)
    assert next(m for m in items if m.field == "a.income").reason is MissingReason.UNVERIFIED


def test_disagreeing_sources_make_a_field_disputed():
    case = full_file()
    case.obs("obs_score2", "a.score", 580, source="src_pay", stype="paystub")  # unresolved
    results, items = audit(case)
    assert results["rule_score"].status.value == "not_evaluable"
    (score,) = items
    assert (score.field, score.reason) == ("a.score", MissingReason.DISPUTED)


def test_a_failed_source_requirement_makes_a_field_uncorroborated():
    _, items = audit(thin_file())
    name = next(m for m in items if m.field == "a.name")
    assert name.reason is MissingReason.UNCORROBORATED
    assert name.impact is MissingImpact.DEGRADING  # the rule only flags


def test_when_rules_disagree_on_the_reason_the_first_in_priority_wins():
    assert REASON_PRIORITY[0] is MissingReason.ABSENT
    case = full_file()
    case.obs("obs_score2", "a.score", 580, source="src_pay", stype="paystub")
    twice = SourceRequirementRule(
        id="rule_score2", field="a.score", min_sources=2, on_fail="escalate", **COMMON
    )
    _, items = audit(case, rules=(MIN_SCORE, twice))
    (score,) = items
    assert score.reason is MissingReason.DISPUTED  # beats uncorroborated
    assert score.required_by == ("rule_score", "rule_score2")


def test_a_rule_that_is_not_evaluable_for_a_unit_is_not_missing_information():
    case = Case()
    case.obs("obs_amt", "a.score", 700, unit="USD")
    rule = ThresholdRule(
        id="rule_u", field="a.score", operator="ge", operand=1, unit="EUR", on_fail="deny", **COMMON
    )
    results, items = audit(case, rules=(rule,))
    assert results["rule_u"].status.value == "not_evaluable"
    assert items == ()


def test_impact_follows_the_effect_of_the_rules_that_need_the_item():
    _, items = audit(thin_file())
    impacts = {m.field: m.impact for m in items}
    assert impacts["a.income"] is MissingImpact.BLOCKING
    assert impacts["a.name"] is MissingImpact.DEGRADING


def test_suggested_sources_come_from_the_field_map():
    _, items = audit(thin_file())
    by_field = {m.field: m for m in items}
    assert by_field["a.income"].suggested_sources == ("paystub",)
    assert by_field["a.score"].suggested_sources == ("bureau",)
    assert by_field["a.name"].suggested_sources == ()
    assert "It could come from: paystub." in by_field["a.income"].description


# ---------------------------------------------------------------------- the ranking


def test_ranked_missing_info_report():
    """Acceptance: the thin file misses three things. The income would clear the most
    blockers (its required-evidence rule, the ratio rule that needs it, its own item); the
    score clears two; the name clears none, since its rule only flags."""
    results, items = audit(thin_file())
    assert [(m.rank, m.field, m.reason.value) for m in items] == [
        (1, "a.income", "absent"),
        (2, "a.score", "absent"),
        (3, "a.name", "uncorroborated"),
    ]
    income, score, name = items
    assert set(income.would_clear) == {
        results["rule_income"].id,
        results["rule_ratio"].id,
        income.id,
    }
    assert set(score.would_clear) == {results["rule_score"].id, score.id}
    assert name.would_clear == ()
    # two blocking items remain either way: no single one unblocks the verdict
    assert not any(m.unblocks for m in items)


def test_the_only_missing_item_unblocks():
    case = thin_file()
    case.obs("obs_score", "a.score", 700, source="src_bur", stype="bureau")
    _, items = audit(case, rules=(INCOME_REQUIRED, MAX_RATIO, MIN_SCORE))
    (income,) = items
    assert income.unblocks and income.rank == 1


def test_another_blocker_keeps_an_item_from_unblocking():
    case = thin_file()
    case.obs("obs_score", "a.score", 700, source="src_bur", stype="bureau")
    rules = (INCOME_REQUIRED, MAX_RATIO, MIN_SCORE)
    usable = case.usable()
    results = evaluate_policy(
        rules,
        proposal=case.proposal(),
        sources=tuple(case.sources.values()),
        usable=usable,
        conflicts=(),
        proposal_hash=HASH,
    )
    (income,) = missing_information(
        rules,
        results,
        usable=usable,
        conflicts=(),
        verifications=(),
        omissions=(),
        unresolved_refs=("ev_ghost",),
        pack=PACK,
        proposal_hash=HASH,
        proposed_decision=case.decision,
    )
    assert not income.unblocks


def test_ties_are_broken_by_the_strongest_effect_then_the_field():
    deny = ThresholdRule(
        id="rule_b", field="b.x", operator="ge", operand=0, on_fail="deny", **COMMON
    )
    escalate = ThresholdRule(
        id="rule_a",
        field="a.x",
        operator="ge",
        operand=0,
        on_fail="escalate",
        **COMMON,
    )
    _, items = audit(Case(), rules=(escalate, deny), pack=None)
    # both clear two blockers (their rule and themselves); b.x's rule could deny
    assert [m.field for m in items] == ["b.x", "a.x"]
    same = ThresholdRule(
        id="rule_c", field="c.x", operator="ge", operand=0, on_fail="deny", **COMMON
    )
    _, items = audit(Case(), rules=(same, deny), pack=None)
    assert [m.field for m in items] == ["b.x", "c.x"]


def test_forbidden_rules_never_ask_for_information():
    from core.contracts import ForbiddenRule

    case = Case()
    case.tool("tc_1", "pay.run")
    rule = ForbiddenRule(id="rule_f", tools=["pay.run"], on_fail="deny", **COMMON)
    results, items = audit(case, rules=(rule,), pack=None)
    assert results["rule_f"].status.value == "fail"
    assert items == ()
