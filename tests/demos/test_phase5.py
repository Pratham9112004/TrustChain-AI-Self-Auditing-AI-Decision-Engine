"""The Phase 5 demo: each planted change lowers its own confidence component."""

from __future__ import annotations

import pytest

from core.contracts import BlockerCode, VerdictCode
from demos import phase5_confidence as demo


@pytest.fixture(scope="module")
def results():
    return demo.run()


def test_every_variant_moves_the_component_it_targets(results):
    assert demo.mismatches(results) == []


def test_the_clean_file_is_approved_with_its_breakdown_in_the_trace(results):
    r = results["clean"]
    assert r.verdict is VerdictCode.ALLOW and r.trace.verdict.blockers == ()
    c = r.trace.verdict.confidence
    assert c.overall == pytest.approx(0.869483, abs=1e-6)
    assert not c.is_probability
    # the only doubt: hand-set source priors (DTI rests on paystub x application)
    assert demo.components(r)["source_reliability"] == pytest.approx(
        (0.8 + 0.95 + 0.8 * 0.6 + 0.95 + 0.6) / 5, abs=1e-6
    )


def test_an_unstable_agent_is_escalated_on_confidence_alone(results):
    r = results["unstable agent"]
    assert demo.components(r)["agreement"] == pytest.approx(2 / 4, abs=1e-6)
    assert [b.code for b in r.trace.verdict.blockers] == [BlockerCode.LOW_CONFIDENCE]


def test_no_priors_means_every_source_counts_as_a_coin_flip(results):
    c = results["no priors"].trace.verdict.confidence
    assert set(c.source_reliability.values()) == {0.5}


def test_main_prints_the_breakdown_and_the_table(capsys):
    assert demo.main([]) == 0
    out = capsys.readouterr().out
    assert "confidence 0.869 (uncalibrated, evidence_product_v1)" in out
    assert "unstable agent" in out and "*0.50" in out
    assert "MISMATCH" not in out


def test_main_exits_nonzero_on_a_mismatch(capsys, monkeypatch, results):
    swapped = {**results, "no priors": results["clean"]}
    monkeypatch.setattr(demo, "run", lambda: swapped)
    assert demo.main([]) == 1
    assert "MISMATCH no priors: source_reliability should fall" in capsys.readouterr().out
