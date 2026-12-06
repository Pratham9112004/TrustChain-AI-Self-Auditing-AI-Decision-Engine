"""The synthetic loan world: deterministic, hidden truth, a bureau that degrades."""

from __future__ import annotations

import pytest

from simulator.loan_world import LoanWorld, Truth, default_probability

N = 400


def test_cases_are_deterministic_and_independent_of_order():
    w = LoanWorld()
    assert w.case(17) == w.case(17) == LoanWorld().case(17)
    assert w.case(17) != w.case(18) and LoanWorld(seed=8).case(17) != w.case(17)


def test_cases_are_plausible():
    for i in range(50):
        c = LoanWorld().case(i)
        assert 3000 <= c.truth.monthly_income <= 9000
        assert 0.09 <= c.truth.dti <= 0.56
        assert 520 <= c.truth.credit_score <= 820
        assert 0 < c.p_default < 1 and isinstance(c.defaulted, bool)
        assert c.revealed_facts()["applicant.annual_income"] == pytest.approx(
            c.truth.monthly_income * 12
        )


def test_default_risk_rises_with_debt_and_falls_with_score():
    base = Truth(5000, 1500, 690, 10000)
    assert default_probability(Truth(5000, 2500, 690, 10000)) > default_probability(base)
    assert default_probability(Truth(5000, 1500, 780, 10000)) < default_probability(base)


def test_the_bureau_degrades_at_the_configured_case():
    w = LoanWorld(degrade_at=N // 2)
    before = [w.case(i) for i in range(N // 2)]
    after = [w.case(i) for i in range(N // 2, N)]
    assert not any(c.bureau_degraded for c in before) and all(c.bureau_degraded for c in after)

    def wrong_debt(cases):
        return sum(c.reports.bureau_debt != c.truth.monthly_debt for c in cases) / len(cases)

    assert wrong_debt(before) < 0.08 and 0.45 < wrong_debt(after) < 0.75


def test_other_sources_do_not_change_with_the_bureau():
    w = LoanWorld(degrade_at=N // 2)

    def wrong_pay(cases):
        return sum(c.reports.paystub_income != c.truth.monthly_income for c in cases) / len(cases)

    before = [w.case(i) for i in range(N // 2)]
    after = [w.case(i) for i in range(N // 2, N)]
    assert abs(wrong_pay(before) - wrong_pay(after)) < 0.05
