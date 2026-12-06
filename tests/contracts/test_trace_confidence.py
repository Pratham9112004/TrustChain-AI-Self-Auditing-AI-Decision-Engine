"""The trace recomputes its confidence breakdown (ADR-029): it can't be narrated."""

from __future__ import annotations

import copy

import pytest

from core.contracts import Decision, DecisionProposal, compute_input_fingerprint
from tests.contracts.builders import build, expect_invalid, minimal_trace_dict, seal


@pytest.fixture
def minimal():
    return copy.deepcopy(minimal_trace_dict())


def conf(trace):
    return trace["verdict"]["confidence"]


def component(trace, name):
    return next(c for c in conf(trace)["components"] if c["name"] == name)


def test_the_breakdown_is_in_the_trace_and_matches_its_findings(minimal):
    t = build(minimal, rescore_confidence=False)
    c = t.verdict.confidence
    assert c.method == "evidence_product_v1" and not c.is_probability
    assert c.components[0].name == "claim_support"
    assert c.overall == pytest.approx(0.9**0.5, abs=1e-6)


@pytest.mark.parametrize(
    ("name", "value"),
    [("claim_support", 0.5), ("source_reliability", 0.99), ("completeness", 0.1)],
)
def test_a_narrated_component_value_is_rejected(minimal, name, value):
    component(minimal, name)["value"] = value
    expect_invalid(minimal, f"component {name}: value {value}", rescore_confidence=False)


def test_a_narrated_overall_is_rejected(minimal):
    conf(minimal)["overall"] = 0.99
    expect_invalid(
        minimal, "confidence overall 0.99, recomputed 0.948683", rescore_confidence=False
    )


def test_refs_must_be_the_ones_the_scorer_names(minimal):
    component(minimal, "claim_support")["refs"] = ["cv_x"]
    expect_invalid(minimal, "component claim_support: refs", rescore_confidence=False)


def test_an_unknown_method_cannot_be_recomputed(minimal):
    conf(minimal)["method"] = "weighted_mean_v1"
    expect_invalid(minimal, "method 'weighted_mean_v1' is unknown", rescore_confidence=False)


def test_the_heuristic_cannot_claim_to_be_calibrated(minimal):
    conf(minimal)["calibration"] = "calibrated"
    conf(minimal)["calibration_model"] = "isotonic@1"
    expect_invalid(
        minimal, "is uncalibrated; it cannot claim calibration", rescore_confidence=False
    )


def test_reliabilities_must_cover_exactly_the_case_source_types(minimal):
    conf(minimal)["source_reliability"] = {"record": 0.9, "ghost": 0.1}
    expect_invalid(minimal, "exactly the case's source types", rescore_confidence=False)
    conf(minimal)["source_reliability"] = {}
    expect_invalid(minimal, "exactly the case's source types", rescore_confidence=False)


def test_a_dropped_component_is_rejected(minimal):
    conf(minimal)["components"] = conf(minimal)["components"][:-1]
    expect_invalid(minimal, "confidence components must be", rescore_confidence=False)


def test_weights_are_configuration_and_are_recomputed_with(minimal):
    """A pack may weigh components differently; the trace recomputes with the recorded
    weights, so a reweighted breakdown is valid if its overall follows."""
    component(minimal, "source_reliability")["weight"] = 2.0
    t = build(minimal)  # rescored: same components, the overall follows the weight
    assert t.verdict.confidence.overall == pytest.approx(0.81, abs=1e-6)
    conf(minimal)["overall"] = 0.948683  # the old overall no longer follows
    expect_invalid(minimal, "confidence overall", rescore_confidence=False)


def test_low_confidence_still_has_to_match_the_threshold(minimal):
    conf(minimal)["escalation_threshold"] = 0.99
    expect_invalid(minimal, "LOW_CONFIDENCE blocker must be present exactly when")


# ---------------------------------------------------------------------- self-consistency


def sampled(trace, *decisions):
    p = DecisionProposal.model_validate(trace["proposal"])
    samples = [
        p.model_copy(update={"id": f"prop_s{i}", "proposed_decision": Decision(d)})
        for i, d in enumerate(decisions)
    ]
    trace["self_consistency"] = {
        "samples": [
            {
                "proposal_id": s.id,
                "proposal_hash": s.content_hash(),
                "proposed_decision": s.proposed_decision.value,
            }
            for s in samples
        ]
    }
    return trace


def test_samples_add_an_agreement_component(minimal):
    t = build(sampled(minimal, "approve", "deny"))
    agreement = next(c for c in t.verdict.confidence.components if c.name == "agreement")
    assert agreement.value == pytest.approx(2 / 3, abs=1e-6)
    assert t.self_consistency is not None and len(t.self_consistency.samples) == 2


def test_samples_are_part_of_the_input_fingerprint(minimal):
    t = sampled(minimal, "approve")
    seal(t)
    hashes = [s["proposal_hash"] for s in t["self_consistency"]["samples"]]
    assert t["input_fingerprint"] != compute_input_fingerprint(t["proposal_hash"], ())
    sources = build(copy.deepcopy(t)).sources
    assert t["input_fingerprint"] == compute_input_fingerprint(t["proposal_hash"], sources, hashes)


def test_a_narrated_sample_decision_is_caught_by_the_agreement_check(minimal):
    t = build(sampled(minimal, "approve")).model_dump(mode="json")
    t["self_consistency"]["samples"][0]["proposed_decision"] = "deny"
    expect_invalid(t, "component agreement: value 1.0, recomputed 0.5", rescore_confidence=False)


def test_agreement_without_samples_is_rejected(minimal):
    t = build(sampled(minimal, "approve")).model_dump(mode="json")
    t["self_consistency"] = None
    expect_invalid(t, "confidence components must be", rescore_confidence=False)


def test_without_samples_the_fingerprint_is_unchanged():
    """Traces stored before samples existed keep their fingerprint."""
    assert compute_input_fingerprint("sha256:" + "0" * 64, ()) == compute_input_fingerprint(
        "sha256:" + "0" * 64, (), ()
    )
