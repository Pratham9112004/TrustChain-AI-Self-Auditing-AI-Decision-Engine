"""Policy variants, their backtest, admissibility, and the policy-only fast path."""

from __future__ import annotations

import pytest

from core.attribution import Change, CounterfactualRunner, generate_variants
from core.attribution.settings import AdmissibilitySettings, VariantSettings
from core.attribution.variants import HistoryCase, PolicyVariant, VariantScores, backtest, gate
from core.contracts import CauseDetail, Estimator, RegretCosts, VerdictCode
from core.policy.pack import PolicyRegistry
from core.verification.pack import PackRegistry
from demos import phase8_attribution as demo

V = VerdictCode


@pytest.fixture(scope="module")
def loan():
    policy = PolicyRegistry.from_dir(demo.PLUGINS / "policy_packs").for_task("loan_underwriting")
    pack = PackRegistry.from_dir(demo.PLUGINS / "verification_packs").for_task("loan_underwriting")
    return policy, pack


def by_id(variants: tuple[PolicyVariant, ...]) -> dict[str, PolicyVariant]:
    return {v.id: v for v in variants}


def test_threshold_moves_are_relative_and_go_both_ways(loan):
    policy, pack = loan
    v = by_id(generate_variants(policy, pack, VariantSettings()))
    tight = v["tighten:rule_loan.max_dti:0.1"]
    assert tight.rule.operand == pytest.approx(0.387)  # type: ignore[union-attr]
    assert tight.detail is CauseDetail.THRESHOLD_TOO_LOOSE
    assert v["loosen:rule_loan.max_dti:0.05"].rule.operand == pytest.approx(0.4515)  # type: ignore[union-attr]
    # an integer limit stays an integer, rounded outward
    assert v["tighten:rule_loan.min_credit_score:0.025"].rule.operand == 636  # type: ignore[union-attr]
    assert v["loosen:rule_loan.min_credit_score:0.025"].rule.operand == 604  # type: ignore[union-attr]
    assert v["tighten:rule_loan.large_loan_review:0.1"].rule.above == 45000  # type: ignore[union-attr]
    assert all(x.rule.version != "1.0.0" for x in v.values())


def test_guards_soft_and_missing_variants(loan):
    policy, pack = loan
    v = by_id(generate_variants(policy, pack, VariantSettings()))
    guard = v["guard:bureau.has_default"]
    assert guard.adds and guard.detail is CauseDetail.MATERIAL_FIELD_UNGUARDED
    assert guard.rule.id == "rule_loan.guard_bureau_has_default"
    assert "harden:rule_loan.identity_corroborated" in v
    assert "missing:rule_loan.identity_corroborated" in v
    # fields a rule already reads get no guard
    assert not any(k.startswith("guard:applicant.dti") for k in v)


def test_settings_switch_variant_families_off(loan):
    policy, pack = loan
    off = VariantSettings(
        steps=(0.05,), loosen=False, material_guards=False, strengthen_missing=False,
        harden_soft=False,
    )  # fmt: skip
    ids = set(by_id(generate_variants(policy, pack, off)))
    assert ids and all(i.startswith("tighten:") and i.endswith(":0.05") for i in ids)
    assert generate_variants(None, pack, VariantSettings()) == ()


def test_apply_replaces_or_adds_and_refuses_what_does_not_fit(loan):
    policy, pack = loan
    v = by_id(generate_variants(policy, pack, VariantSettings()))
    rules = policy.rules
    replaced = v["tighten:rule_loan.max_dti:0.1"].apply(rules)
    assert replaced is not None and len(replaced) == len(rules)
    added = v["guard:bureau.has_default"].apply(rules)
    assert added is not None and len(added) == len(rules) + 1
    assert v["guard:bureau.has_default"].apply(added) is None  # already there
    assert v["tighten:rule_loan.max_dti:0.1"].apply(()) is None  # no rule to replace


def test_gate_treats_warnings_as_allow():
    assert gate(V.ALLOW_WITH_WARNINGS) is V.ALLOW
    assert gate(V.ESCALATE_TO_HUMAN) is V.ESCALATE_TO_HUMAN


# ---------------------------------------------------------------------- admissibility


def scores(estimator: Estimator, saved: list[float], changed: list[bool]) -> VariantScores:
    s = VariantScores(variant=_dummy(), estimator=estimator)
    for i, (x, c) in enumerate(zip(saved, changed, strict=True)):
        s.saved[f"trc_{i}"], s.changed[f"trc_{i}"] = x, c
    return s


def _dummy() -> PolicyVariant:
    policy = PolicyRegistry.from_dir(demo.PLUGINS / "policy_packs").for_task("loan_underwriting")
    assert policy is not None
    return by_id(generate_variants(policy, None, VariantSettings()))[
        "tighten:rule_loan.max_dti:0.1"
    ]


def test_expected_estimator_needs_the_minimum_gain():
    a = AdmissibilitySettings(min_gain=1.0)
    assert scores(Estimator.EXPECTED, [0.6, 0.6], [True, True]).summary(a).admissible
    assert not scores(Estimator.EXPECTED, [0.6, 0.3], [True, True]).summary(a).admissible
    # excluding the attributed case is not hindsight-free otherwise
    s = scores(Estimator.EXPECTED, [0.6, 0.6], [True, True]).summary(a, exclude="trc_0")
    assert not s.admissible and s.history == 1 and s.gain == 0.6


def test_realized_estimator_needs_enough_changes_and_significance():
    a = AdmissibilitySettings(min_changed=5, z=1.645)
    good = scores(Estimator.REALIZED, [1.0, 1.0, 0.9, 1.0, -0.1, 0.0], [True] * 5 + [False])
    s = good.summary(a)
    assert s.admissible and s.changed == 5 and s.z is not None and s.z > 1.645
    few = scores(Estimator.REALIZED, [1.0] * 4, [True] * 4)
    assert not few.summary(a).admissible
    noisy = scores(Estimator.REALIZED, [1.0, -0.5, -0.5, 1.0, -0.5], [True] * 5)
    assert not noisy.summary(a).admissible
    same = scores(Estimator.REALIZED, [0.5] * 5, [True] * 5).summary(a)
    assert same.admissible and same.z == 99  # no spread: capped, not infinite


def test_backtest_uses_expected_regret_only_when_every_case_knows_it(small):
    traces = [small.world.repo.load_trace(t) for t in small.planted.values()]
    variant = _dummy()

    def block(trace, v, rules):
        return V.BLOCK

    costs = {"loan_underwriting": RegretCosts()}
    exp = backtest([variant], [HistoryCase(t, False, 0.25) for t in traces], block, costs)
    real = backtest(
        [variant], [HistoryCase(t, False, 0.25 if i else None) for i, t in enumerate(traces)],
        block, costs,
    )  # fmt: skip
    assert exp[variant.id].estimator is Estimator.EXPECTED
    assert real[variant.id].estimator is Estimator.REALIZED
    t = traces[0]
    base = RegretCosts().expected(t.verdict.code, 0.25)
    assert exp[variant.id].saved[t.trace_id] == pytest.approx(base - 0.125)


# ---------------------------------------------------------------------- fast path


def test_the_policy_fast_path_equals_a_full_replay(small, settings):
    """Every variant on every judged audit of the small deployment: evaluating only the
    changed rule (when it ends the same) gives the verdict a replay from OBSERVE gives."""
    engine = demo.engine_for(small.world, "production", settings)
    checked = 0
    for rec in small.world.loop.records():
        trace = small.world.repo.load_trace(rec.trace_id)
        runner = CounterfactualRunner(trace, small.world.pipeline_for(trace))
        for v in generate_variants(runner.policy, runner.pack, VariantSettings()):
            rules = v.apply(trace.policy_rules)
            if rules is None:
                continue
            full = runner.run(Change(rules=rules, evidence=trace.evidence))
            assert full.verdict is not None
            assert engine._rerun_rules(trace, v, rules) is full.verdict.code, (trace.trace_id, v.id)
            checked += 1
    assert checked > 500
