"""Every planted claim gets its planted status, and the trace says how (all four methods)."""

from __future__ import annotations

import pytest

from core.contracts import VerdictCode, VerificationLayer
from tests.kit.component import EXPECTED, run_planted


@pytest.fixture(scope="module")
def result():
    audited, _ = run_planted()
    return audited


def test_every_claim_gets_the_status_it_was_planted_with(result):
    t = result.trace
    got = {
        c: (t.verification_of(c).status.value, getattr(t.verification_of(c).reason, "value", None))
        for c in EXPECTED
    }
    assert got == EXPECTED


def test_the_methods_cover_every_layer(result):
    t = result.trace
    methods = {t.verification_of(c).method for c in EXPECTED}
    assert methods == {
        "field_map_match",
        "claim_guided_parse",
        "derivation_recompute",
        "llm_entailment",
    }
    assert t.verification_of("clm_purpose").layer is VerificationLayer.LLM
    (q,) = t.verification_of("clm_purpose").citations
    assert q.quote == "message queue for the order service"
    assert [o.field for o in t.omissions] == ["quote.exit_fee"]


def test_the_omission_and_the_contradiction_block_approval(result):
    codes = {b.code.value for b in result.trace.verdict.blockers}
    assert {"claim_contradicted", "material_omission"} <= codes
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN


def test_every_llm_answer_is_cached_for_an_exact_replay():
    _, llm = run_planted()
    assert (llm.misses, llm.hits) == (2, 0)
