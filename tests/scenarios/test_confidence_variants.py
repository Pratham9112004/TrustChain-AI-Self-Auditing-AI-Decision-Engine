"""Each planted change lowers its own confidence component, and the overall score."""

from __future__ import annotations

import pytest

from core.contracts import AuditedDecision, BlockerCode, VerdictCode
from tests.kit.service import VARIANTS, run_confidence


@pytest.fixture(scope="module")
def results():
    return run_confidence()


def components(result: AuditedDecision) -> dict[str, float]:
    return {c.name: c.value for c in result.trace.verdict.confidence.components}


@pytest.mark.parametrize("variant", [v for v in VARIANTS if v.target], ids=lambda v: v.name)
def test_every_variant_moves_the_component_it_targets(results, variant):
    base = results["clean"]
    before = components(base).get(variant.target, 1.0)  # agreement: absent (neutral) unsampled
    after = components(results[variant.name]).get(variant.target)
    assert after is not None and after < before
    assert (
        results[variant.name].trace.verdict.confidence.overall
        < base.trace.verdict.confidence.overall
    )


def test_no_score_is_labelled_a_probability(results):
    assert not any(r.trace.verdict.confidence.is_probability for r in results.values())


def test_the_clean_file_is_approved_with_its_breakdown_in_the_trace(results):
    r = results["clean"]
    assert r.verdict is VerdictCode.ALLOW and r.trace.verdict.blockers == ()
    c = r.trace.verdict.confidence
    # the only doubt: hand-set source priors. Register and registry agree on the cost, so
    # the share is derived once, from the registry's reading: requirements x registry.
    reliability = (0.8 + 0.95 + 0.8 * 0.95 + 0.95 + 0.6) / 5
    assert components(r)["source_reliability"] == pytest.approx(reliability, abs=1e-6)
    assert c.overall == pytest.approx(reliability**0.5, abs=1e-5)  # weight 0.5, rest 1


def test_an_unstable_agent_is_escalated_on_confidence_alone(results):
    r = results["unstable agent"]
    assert components(r)["agreement"] == pytest.approx(2 / 4, abs=1e-6)
    assert [b.code for b in r.trace.verdict.blockers] == [BlockerCode.LOW_CONFIDENCE]
    assert r.verdict is VerdictCode.ESCALATE_TO_HUMAN


def test_no_priors_means_every_source_counts_as_a_coin_flip(results):
    c = results["no priors"].trace.verdict.confidence
    assert set(c.source_reliability.values()) == {0.5}
