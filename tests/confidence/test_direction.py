"""Phase 5 acceptance: each component moves confidence in the expected direction.

Every test changes exactly one input of the baseline case (``builders.Case``) and checks
three things: the component it targets moves the expected way, the overall score moves
the same way, and every *other* component stays where it was. The last part is what
makes these tests about one component each, rather than about the case.
"""

from __future__ import annotations

import random

import pytest

from core.contracts import SelfConsistency
from tests.confidence.builders import (
    Case,
    agent_claim,
    conflict,
    contradicted,
    evidence,
    flagged,
    llm_supported,
    missing,
    observation,
    passed,
    proposal,
    source,
    supported,
    unsupported,
    values,
)

BASE = Case()


def moved(before: Case, after: Case, name: str) -> tuple[float, float, float, float]:
    """(component before, after, overall before, after); asserts nothing else moved."""
    b, a = before.score(), after.score()
    vb, va = values(b), values(a)
    others = {k for k in vb.keys() & va.keys() if k != name}
    assert {k: vb[k] for k in others} == {k: va[k] for k in others}, f"only {name} may move"
    return vb[name], va[name], b.overall, a.overall


def test_the_baseline_is_supported_and_uncalibrated():
    b = BASE.score()
    assert values(b) == {
        "claim_support": 1.0,
        "source_reliability": 0.7,  # mean of doc 0.8 and db 0.6
        "conflict": 1.0,
        "completeness": 1.0,
        "policy_flags": 1.0,
    }
    assert b.overall == pytest.approx(0.7**0.5, abs=1e-6)
    assert b.method == "evidence_product_v1"
    assert b.calibration.value == "uncalibrated" and not b.is_probability


# ---------------------------------------------------------------------- claim support


@pytest.mark.parametrize(
    ("verification", "expected"),
    [(llm_supported("b"), 0.75), (unsupported("b"), 0.5), (contradicted("b"), 0.5)],
    ids=["llm_only", "unsupported", "contradicted"],
)
def test_weaker_support_lowers_claim_support(verification, expected):
    # equal reliabilities, so dropping a claim's sources can't move source_reliability
    even = BASE.but(reliability={"doc": 0.8, "db": 0.8})
    after = even.but(verifications=(supported("a"), verification))
    before_v, after_v, before, now = moved(even, after, "claim_support")
    assert (before_v, after_v) == (1.0, expected)
    assert now < before


def test_llm_support_counts_less_than_deterministic_but_more_than_none():
    llm = BASE.but(verifications=(supported("a"), llm_supported("b")))
    none = BASE.but(verifications=(supported("a"), unsupported("b")))
    # the LLM claim's bases change (quote vs observation) but here rest on the same source
    assert none.score().overall < llm.score().overall < BASE.score().overall


@pytest.mark.parametrize("seed", range(200))
def test_losing_support_never_raises_confidence(seed):
    """Unsupporting a claim drops its sources from source_reliability, which can *raise*
    that component (here: losing the claim on the weak source). The overall still falls,
    because claim support loses a factor (k-1)/k and the reliability mean gains at most
    k/(k-1), counted with a weight (0.5) no bigger than claim support's (1)."""
    rng = random.Random(seed)
    keys = [f"k{i}" for i in range(rng.randint(1, 5))]
    claims = tuple(agent_claim(k) for k in keys)
    base = Case(
        proposal=proposal(claims),
        observations=tuple(observation(k) for k in keys),
        verifications=tuple(supported(k) for k in keys),
        evidence=tuple(evidence(k) for k in keys),
        sources=tuple(source(k) for k in keys),
        reliability={k: rng.uniform(0.01, 0.99) for k in keys},
        policy_rules=(),
        policy_results=(),
    )
    victim = rng.choice(keys)
    worse = base.but(
        verifications=tuple(unsupported(k) if k == victim else supported(k) for k in keys)
    )
    assert worse.score().overall < base.score().overall


def test_a_proposal_without_claims_has_no_support_and_zero_confidence():
    empty = BASE.but(proposal=proposal(()), verifications=())
    b = empty.score()
    assert values(b)["claim_support"] == values(b)["source_reliability"] == 0.0
    assert b.overall == 0.0 and b.below_threshold


def test_claim_support_refs_name_the_verifications_that_lowered_it():
    b = BASE.but(verifications=(supported("a"), unsupported("b"))).score()
    support = next(c for c in b.components if c.name == "claim_support")
    assert support.refs == ("cv_b",)


# ---------------------------------------------------------------------- source reliability


def test_more_reliable_sources_raise_source_reliability():
    after = BASE.but(reliability={"doc": 0.8, "db": 0.9})
    before_v, after_v, before, now = moved(BASE, after, "source_reliability")
    assert (before_v, after_v) == (0.7, 0.85)
    assert now > before


def test_corroboration_by_an_independent_source_raises_reliability():
    """clm_a cites both ev_a (doc 0.8) and, via a second observation, ev_b (db 0.6):
    it is wrong only if both are, so 1 - 0.2 * 0.4 = 0.92 instead of 0.8."""
    corroborated = supported("a", observations=("obs_a", "obs_b2"))
    corroborated = corroborated.model_copy(update={"checked_evidence_ids": ("ev_a", "ev_b")})
    after = BASE.but(
        proposal=proposal((agent_claim("a", "ev_a", "ev_b"), agent_claim("b"))),
        observations=(
            observation("a"),
            observation("b"),
            observation("b").model_copy(update={"id": "obs_b2", "field": "x.a"}),
        ),
        verifications=(corroborated, supported("b")),
    )
    before_v, after_v, before, now = moved(BASE, after, "source_reliability")
    assert after_v == pytest.approx((0.92 + 0.6) / 2)
    assert after_v > before_v and now > before


def test_an_unsupported_claim_does_not_count_its_sources():
    """Reliability is about what the proposal rests on: SUPPORTED claims only."""
    b = BASE.but(verifications=(supported("a"), unsupported("b"))).score()
    rel = next(c for c in b.components if c.name == "source_reliability")
    assert rel.value == 0.8 and rel.refs == ("src_a",)


# ---------------------------------------------------------------------- agreement


def samples(*decisions: str) -> SelfConsistency:
    return SelfConsistency.from_proposals(
        BASE.proposal,
        [
            proposal(BASE.proposal.claims, decision=d, pid=f"prop_s{i}")
            for i, d in enumerate(decisions)
        ],
    )


def test_agreement_is_absent_without_samples():
    assert "agreement" not in values(BASE.score())


def test_unanimous_samples_are_neutral():
    b = BASE.but(self_consistency=samples("approve", "approve", "approve")).score()
    assert values(b)["agreement"] == 1.0
    assert b.overall == BASE.score().overall


@pytest.mark.parametrize(
    ("decisions", "expected"),
    [
        (("approve", "approve", "deny"), 3 / 4),
        (("approve", "deny", "deny"), 2 / 4),
        (("deny", "deny", "escalate_to_human"), 1 / 4),
    ],
)
def test_disagreeing_samples_lower_agreement(decisions, expected):
    unanimous = BASE.but(self_consistency=samples("approve", "approve", "approve"))
    after = BASE.but(self_consistency=samples(*decisions))
    before_v, after_v, before, now = moved(unanimous, after, "agreement")
    assert (before_v, after_v) == (1.0, pytest.approx(expected, abs=1e-6))
    assert now < before


def test_more_agreeing_samples_raise_agreement():
    few = BASE.but(self_consistency=samples("approve", "deny"))
    many = BASE.but(self_consistency=samples("approve", "approve", "approve", "deny"))
    before_v, after_v, before, now = moved(few, many, "agreement")
    assert after_v > before_v and now > before


def test_duplicate_samples_count_once():
    s = samples("deny")
    doubled = SelfConsistency(samples=(*s.samples, *s.samples))
    assert values(BASE.but(self_consistency=doubled).score())["agreement"] == 0.5


# ---------------------------------------------------------------------- conflict


def test_an_unresolved_conflict_lowers_confidence():
    after = BASE.but(conflicts=(conflict((0.4, 0.0)),))
    before_v, after_v, before, now = moved(BASE, after, "conflict")
    assert before_v == 1.0 and after_v < 1.0 and now < before


def test_a_clearer_resolution_costs_less():
    close = BASE.but(conflicts=(conflict((0.4, 0.0)),))  # unresolved, ~0.6 vs 0.4
    clear = BASE.but(conflicts=(conflict((3.0, 0.0)),))  # resolved, ~0.95 vs 0.05
    assert not close.conflicts[0].resolved and clear.conflicts[0].resolved
    before_v, after_v, before, now = moved(close, clear, "conflict")
    assert after_v > before_v and now > before


def test_a_less_severe_conflict_costs_less():
    severe = BASE.but(conflicts=(conflict((0.4, 0.0), severity=1.0),))
    mild = BASE.but(conflicts=(conflict((0.4, 0.0), severity=0.5),))
    before_v, after_v, before, now = moved(severe, mild, "conflict")
    assert after_v > before_v and now > before


def test_every_further_conflict_compounds():
    one = BASE.but(conflicts=(conflict((0.4, 0.0)),))
    two = BASE.but(conflicts=(conflict((0.4, 0.0)), conflict((0.4, 0.0), cid="cf_b")))
    before_v, after_v, *_ = moved(one, two, "conflict")
    assert after_v == pytest.approx(before_v**2, abs=1e-6)


# ---------------------------------------------------------------------- completeness


def test_missing_information_lowers_completeness():
    after = BASE.but(missing_info=(missing("b", "degrading"),))
    before_v, after_v, before, now = moved(BASE, after, "completeness")
    assert (before_v, after_v) == (1.0, 0.75)  # half of one of two fields
    assert now < before


def test_a_blocking_gap_costs_more_than_a_degrading_one():
    degrading = BASE.but(missing_info=(missing("b", "degrading"),))
    blocking = BASE.but(missing_info=(missing("b", "blocking"),))
    before_v, after_v, before, now = moved(degrading, blocking, "completeness")
    assert (before_v, after_v) == (0.75, 0.5)
    assert now < before


def test_a_missing_derivation_input_widens_the_required_set():
    """x.c is no rule's field but is missing (a derived field's input): 1 of 3 lost."""
    after = BASE.but(missing_info=(missing("c"),))
    assert values(after.score())["completeness"] == pytest.approx(2 / 3, abs=1e-6)


def test_completeness_is_full_when_the_policy_requires_nothing():
    b = BASE.but(policy_rules=(), policy_results=()).score()
    assert values(b)["completeness"] == 1.0


# ---------------------------------------------------------------------- policy flags


def test_a_flagged_soft_rule_lowers_confidence():
    after = BASE.but(policy_results=(passed("a"), flagged("b")))
    before_v, after_v, before, now = moved(BASE, after, "policy_flags")
    assert (before_v, after_v) == (1.0, 0.5)
    assert now < before


def test_a_flag_for_missing_data_is_counted_by_completeness_not_twice():
    not_evaluable = flagged("b").model_copy(update={"status": "not_evaluable"})
    b = BASE.but(policy_results=(passed("a"), not_evaluable)).score()
    assert values(b)["policy_flags"] == 1.0


# ---------------------------------------------------------------------- weights


def test_a_bigger_weight_counts_a_doubt_more():
    light = BASE.but(weights={"source_reliability": 0.5})
    heavy = BASE.but(weights={"source_reliability": 2.0})
    assert heavy.score().overall < light.score().overall


def test_a_zero_weight_records_a_component_without_counting_it():
    off = BASE.but(weights={"source_reliability": 0.0}).score()
    assert values(off)["source_reliability"] == 0.7  # still recorded
    assert off.overall == 1.0


def test_a_source_nothing_rests_on_changes_nothing():
    extra = BASE.but(
        sources=(*BASE.sources, source("z")),
        evidence=(*BASE.evidence, evidence("z")),
        reliability={**BASE.reliability, "z": 0.1},
    )
    assert extra.score().overall == BASE.score().overall
