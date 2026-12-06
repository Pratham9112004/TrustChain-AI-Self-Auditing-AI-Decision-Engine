"""The confidence formulas piece by piece: combination, rounding, labels, samples, bases."""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from core.contracts import (
    CalibrationStatus,
    Claim,
    ConfidenceBreakdown,
    ConfidenceComponent,
    Conflict,
    SampleMismatchError,
    SelfConsistency,
    Task,
    claim_bases,
)
from core.contracts.confidence import (
    DEFAULT_WEIGHTS,
    LLM_SUPPORT_CREDIT,
    METHOD,
    UNWEIGHED_CONFLICT_DOUBT,
    combine,
)
from tests.confidence.builders import (
    Case,
    agent_claim,
    evidence,
    llm_supported,
    observation,
    proposal,
    supported,
    values,
)


def comp(name: str, value: float, weight: float = 1.0) -> ConfidenceComponent:
    return ConfidenceComponent(name=name, value=value, weight=weight, explanation="t")


# ---------------------------------------------------------------------- combination


def test_combine_is_the_weighted_product():
    parts = [comp("a", 0.9), comp("b", 0.64, 0.5), comp("c", 0.5, 2.0)]
    assert combine(parts) == round(0.9 * 0.8 * 0.25, 6)


def test_neutral_components_change_nothing():
    assert combine([comp("a", 0.7)]) == combine([comp("a", 0.7), comp("b", 1.0, 3.0)])


def test_a_zero_component_with_weight_zeroes_the_overall_but_not_without():
    assert combine([comp("a", 0.9), comp("b", 0.0)]) == 0.0
    assert combine([comp("a", 0.9), comp("b", 0.0, 0.0)]) == 0.9  # 0 ** 0 == 1


def test_values_and_overall_are_rounded_to_six_decimals():
    b = Case(reliability={"doc": 1 / 3, "db": 1 / 3}).score()
    rel = values(b)["source_reliability"]
    assert rel == round(1 / 3, 6)
    assert b.overall == round(math.sqrt(rel), 6)


def test_component_order_and_default_weights_are_fixed():
    b = Case().score()
    assert [c.name for c in b.components] == [
        "claim_support",
        "source_reliability",
        "conflict",
        "completeness",
        "policy_flags",
    ]
    assert {c.name: c.weight for c in b.components} == {
        k.value: w for k, w in DEFAULT_WEIGHTS.items() if k.value != "agreement"
    }
    assert b.method == METHOD
    assert b.source_reliability == {"db": 0.6, "doc": 0.8}


def test_explanations_say_what_was_counted():
    b = Case(verifications=(supported("a"), llm_supported("b"))).score()
    text = {c.name: c.explanation for c in b.components}
    assert "1 of 2 agent claim(s) supported by deterministic checks" in text["claim_support"]
    assert f"credit {LLM_SUPPORT_CREDIT:g}" in text["claim_support"]
    assert "hand-set prior means, not learned" in text["source_reliability"]
    assert text["conflict"] == "No conflicting evidence."


def test_an_unweighed_conflict_costs_the_fixed_doubt_unless_resolved():
    bare = Conflict(
        id="cf_x",
        kind="cross_field_inconsistency",
        fields=("x.a", "x.b"),
        claim_ids=("obs_a", "obs_b"),
        severity=1.0,
        description="inconsistent",
    )
    assert values(Case(conflicts=(bare,)).score())["conflict"] == 1 - UNWEIGHED_CONFLICT_DOUBT
    settled = bare.model_copy(
        update={
            "resolution": {
                "method": "manual",
                "chosen_claim_id": "obs_a",
                "rationale": "checked",
            }
        }
    )
    assert values(Case(conflicts=(settled,)).score())["conflict"] == 1.0


def test_a_supported_claim_with_no_traceable_source_counts_as_unreliable():
    """Its observation's evidence is not in the case (e.g. a hand-built input)."""
    orphan = Case(evidence=(evidence("b"),))
    assert values(orphan.score())["source_reliability"] == pytest.approx((0.0 + 0.6) / 2)


# ---------------------------------------------------------------------- calibration label


def test_an_uncalibrated_breakdown_is_not_a_probability():
    b = ConfidenceBreakdown(
        overall=0.8, method="m", components=(comp("a", 0.8),), escalation_threshold=0.5
    )
    assert b.calibration is CalibrationStatus.UNCALIBRATED and not b.is_probability


def test_calibrated_needs_a_named_model_and_vice_versa():
    base = {
        "overall": 0.8,
        "method": "m",
        "components": [comp("a", 0.8).model_dump()],
        "escalation_threshold": 0.5,
    }
    with pytest.raises(ValidationError, match="calibration model is named exactly when"):
        ConfidenceBreakdown.model_validate({**base, "calibration": "calibrated"})
    with pytest.raises(ValidationError, match="calibration model is named exactly when"):
        ConfidenceBreakdown.model_validate({**base, "calibration_model": "isotonic@1"})
    ok = ConfidenceBreakdown.model_validate(
        {**base, "calibration": "calibrated", "calibration_model": "isotonic@1"}
    )
    assert ok.is_probability


# ---------------------------------------------------------------------- self-consistency


def test_samples_record_id_hash_and_decision():
    p = proposal((agent_claim("a"),))
    s = proposal((agent_claim("a"),), decision="deny", pid="prop_s")
    sc = SelfConsistency.from_proposals(p, [s])
    (only,) = sc.samples
    assert (only.proposal_id, only.proposal_hash, only.proposed_decision.value) == (
        "prop_s",
        s.content_hash(),
        "deny",
    )
    assert sc.hashes == (s.content_hash(),)


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"agent_id": "other-agent"}, "is from other-agent@1.0.0"),
        ({"agent_version": "2.0.0"}, "is from test-agent@2.0.0"),
        ({"task": Task(kind="demo", case_id="C-2")}, "is about demo/C-2"),
        ({"task": Task(kind="other", case_id="C-1")}, "is about other/C-1"),
    ],
)
def test_a_sample_must_be_the_same_agent_on_the_same_task(change, match):
    p = proposal((agent_claim("a"),))
    with pytest.raises(SampleMismatchError, match=match):
        SelfConsistency.from_proposals(p, [p.model_copy(update={"id": "prop_s", **change})])


def test_a_sample_identical_to_the_proposal_carries_no_information():
    p = proposal((agent_claim("a"),))
    sc = SelfConsistency.from_proposals(p, [p, p])
    assert sc.distinct(p.content_hash()) == ()
    assert values(Case(proposal=p, self_consistency=sc).score())["agreement"] == 1.0


def test_samples_need_at_least_one():
    with pytest.raises(ValidationError):
        SelfConsistency(samples=())


# ---------------------------------------------------------------------- evidence bases


def test_an_observation_rests_on_one_basis_of_all_its_inputs_sources():
    derived = Claim(
        id="obs_sum", field="x.sum", value=2, derived_from=("obs_a", "obs_b"), derivation="sum_v1"
    )
    claims = {c.id: c for c in (observation("a"), observation("b"), derived)}
    source_of = {"ev_a": "src_a", "ev_b": "src_b"}
    assert claim_bases("obs_sum", claims, {}, source_of) == {frozenset({"src_a", "src_b"})}


def test_an_agent_claim_rests_on_its_quotes_and_its_observations():
    claims = {c.id: c for c in (agent_claim("a"), observation("a"))}
    v = supported("a")
    source_of = {"ev_a": "src_a"}
    assert claim_bases("clm_a", claims, {"clm_a": v}, source_of) == {frozenset({"src_a"})}
    q = llm_supported("a")
    assert claim_bases("clm_a", claims, {"clm_a": q}, source_of) == {frozenset({"src_a"})}


def test_bases_of_unknown_or_unverified_claims_are_empty():
    claims = {"clm_a": agent_claim("a"), "obs_x": observation("x")}
    assert claim_bases("clm_ghost", claims, {}, {}) == set()
    assert claim_bases("clm_a", claims, {}, {}) == set()
    assert claim_bases("obs_x", claims, {}, {}) == set()  # its evidence is unknown
