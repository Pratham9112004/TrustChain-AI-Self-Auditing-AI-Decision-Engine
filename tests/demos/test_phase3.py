"""The Phase 3 demo: every planted claim gets its planted status, and it says how."""

from __future__ import annotations

import pytest

from core.contracts import VerdictCode, VerificationLayer
from demos import phase3_verification as demo


@pytest.fixture(scope="module")
def result():
    audited, _ = demo.run()
    return audited


def test_every_claim_gets_the_status_it_was_planted_with(result):
    assert demo.mismatches(result) == []


def test_the_methods_cover_every_layer(result):
    t = result.trace
    methods = {t.verification_of(c).method for c in demo.EXPECTED}
    assert methods == {
        "field_map_match",
        "claim_guided_parse",
        "derivation_recompute",
        "llm_entailment",
    }
    assert t.verification_of("clm_purpose").layer is VerificationLayer.LLM
    assert [o.field for o in t.omissions] == ["expense.bar_amount"]


def test_the_omission_and_the_contradiction_block_approval(result):
    codes = {b.code.value for b in result.trace.verdict.blockers}
    assert {"claim_contradicted", "material_omission"} <= codes
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN


def test_mismatches_are_reported(result):
    t = result.trace
    tampered = t.model_copy(update={"omissions": ()})
    fake = result.model_copy(update={"trace": tampered})
    assert demo.mismatches(fake) == ["expected exactly one omission: expense.bar_amount"]
    original = demo.EXPECTED["clm_date"]
    demo.EXPECTED["clm_date"] = ("supported", None)
    try:
        assert demo.mismatches(result) == [
            "clm_date: expected supported/None, got contradicted/None"
        ]
    finally:
        demo.EXPECTED["clm_date"] = original


def test_main_prints_the_audit_and_exits_zero(capsys):
    assert demo.main([]) == 0
    out = capsys.readouterr().out
    assert "-> UNSUPPORTED (llm_citation_invalid)  [llm / llm_entailment]" in out
    assert "quote 'team offsite, Hamburg'" in out
    assert "== Omissions" in out and "expense.bar_amount" in out
    assert "LLM calls: 2, each answer cached for an exact replay" in out
    assert "MISMATCH" not in out


def test_main_exits_nonzero_on_a_mismatch(capsys, monkeypatch):
    monkeypatch.setattr(demo, "mismatches", lambda r: ["clm_x: broken"])
    assert demo.main([]) == 1
    assert "MISMATCH clm_x: broken" in capsys.readouterr().out
