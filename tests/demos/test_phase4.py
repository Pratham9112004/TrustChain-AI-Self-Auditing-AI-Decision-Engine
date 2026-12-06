"""The Phase 4 demo: every planted policy result, conflict and missing item comes out."""

from __future__ import annotations

import pytest

from core.contracts import BlockerCode, VerdictCode
from demos import phase4_policy as demo


@pytest.fixture(scope="module")
def results():
    return demo.run()


def test_every_finding_is_the_one_planted(results):
    assert demo.mismatches(results) == []


def test_the_bureau_outweighs_the_self_reported_debt_and_the_dti_follows(results):
    t = results["A"].trace
    by_field = {cf.fields[0]: cf for cf in t.conflicts}
    debt, dti = by_field["applicant.monthly_debt"], by_field["applicant.dti"]
    assert debt.sides[0].value == 2400 and debt.sides[0].share == pytest.approx(19 / 20.5)
    assert dti.sides[0].value == pytest.approx(0.4615)
    assert dti.resolution.chosen_claim_id in {o.id for o in t.observations}
    codes = {b.code for b in t.verdict.blockers}
    assert {BlockerCode.CLAIM_OUTWEIGHED, BlockerCode.POLICY_DENY} <= codes


def test_the_agents_own_dti_claim_is_supported_by_its_own_reading(results):
    """Verification says the agent computed correctly from what it cited; the conflict
    stage says what it cited lost the vote. Both are in the trace."""
    t = results["A"].trace
    assert t.verification_of("clm_dti").status.value == "supported"
    assert "clm_dti" in demo.outweighed(results["A"])


def test_the_thin_file_report_is_ranked_by_what_it_would_clear(results):
    items = results["B"].trace.missing_info
    assert [len(m.would_clear) for m in items] == [4, 2, 2, 0]
    assert items[0].suggested_sources == ("paystub",)
    assert not any(m.unblocks for m in items)


def test_the_forbidden_hard_pull_blocks_case_a_and_the_thin_file_escalates(results):
    a, b = results["A"], results["B"]
    assert a.verdict is VerdictCode.BLOCK and not a.may_execute
    deny = [x for x in a.trace.verdict.blockers if x.code is BlockerCode.POLICY_DENY]
    assert deny, "case A must be blocked by a violated hard rule"
    assert b.verdict is VerdictCode.ESCALATE_TO_HUMAN
    assert all(x.level.value == "escalate" for x in b.trace.verdict.blockers)


def test_main_prints_both_cases_and_exits_zero(capsys):
    assert demo.main([]) == 0
    out = capsys.readouterr().out
    assert "margin 0.45 < 0.5: unresolved" in out
    assert "agent claims on a losing side: clm_debt, clm_dti" in out
    assert "#1 applicant.monthly_income (unverified, blocking)" in out
    assert "MISMATCH" not in out


def test_main_exits_nonzero_on_a_mismatch(capsys, monkeypatch, results):
    tampered = {**demo.EXPECTED, "B": {**demo.EXPECTED["B"], "missing": []}}
    monkeypatch.setattr(demo, "EXPECTED", tampered)
    assert demo.mismatches(results) == [
        "case B: missing [(1, 'applicant.monthly_income', 'unverified'), "
        "(2, 'applicant.monthly_debt', 'absent'), (3, 'bureau.credit_score', 'absent'), "
        "(4, 'applicant.name', 'uncorroborated')]"
    ]
    broken = {
        "A": {"rules": {}, "conflicts": {}, "outweighed": [], "missing": []},
    }
    monkeypatch.setattr(demo, "EXPECTED", broken)
    assert [m.split(":")[0] for m in demo.mismatches(results)] == ["case A"] * 3
    assert demo.main([]) == 1
    assert "MISMATCH case A: rules" in capsys.readouterr().out
