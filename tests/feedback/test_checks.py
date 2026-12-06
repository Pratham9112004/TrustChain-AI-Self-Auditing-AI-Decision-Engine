"""Source checks: revealed facts against the auditor's per-source observations."""

from __future__ import annotations

import pytest

from core.feedback import check_sources
from core.storage import Database
from tests.feedback.builders import WORLD, make_env, packs


@pytest.fixture(scope="module")
def trace():
    with Database() as db:
        yield make_env(db).audit(WORLD.case(0)).trace


def test_true_reports_are_all_confirmed(trace):
    case = WORLD.case(0)
    truth = {
        "applicant.monthly_income": case.reports.paystub_income,
        "applicant.monthly_debt": case.reports.bureau_debt,
        "bureau.credit_score": case.reports.bureau_score,
    }
    checks = check_sources(trace, truth, packs().for_task("loan_underwriting"))
    by_type = {(c.source_type, c.field) for c in checks}
    assert ("paystub", "applicant.monthly_income") in by_type
    assert ("api.credit_bureau", "applicant.monthly_debt") in by_type
    assert ("api.credit_bureau", "bureau.credit_score") in by_type
    bureau_and_pay = [c for c in checks if c.source_type != "db.loan_applications"]
    assert all(c.correct for c in bureau_and_pay)
    assert checks == tuple(sorted(checks, key=lambda c: (c.source_type, c.source_id, c.field)))


def test_a_wrong_statement_is_refuted_within_the_pack_tolerance(trace):
    income = WORLD.case(0).reports.paystub_income
    pack = packs().for_task("loan_underwriting")
    near = check_sources(trace, {"applicant.monthly_income": income + 0.4}, pack)
    far = check_sources(trace, {"applicant.monthly_income": income + 100}, pack)
    assert [c.correct for c in near] == [True]  # tolerance abs 0.5
    assert [c.correct for c in far] == [False]
    assert far[0].stated == income and far[0].actual == income + 100


def test_derived_unknown_and_null_facts_are_not_checked(trace):
    assert check_sources(trace, {"applicant.dti": 0.1}) == ()  # derived observation
    assert check_sources(trace, {"applicant.employment_status": "x"}) == ()  # never observed
    assert check_sources(trace, {"applicant.monthly_income": None}) == ()


def test_free_text_cannot_be_judged_by_code(trace):
    # loan.purpose is free text in the pack: code does not decide meaning, so no update.
    pack = packs().for_task("loan_underwriting")
    assert check_sources(trace, {"loan.purpose": "Boat"}, pack) == ()


def test_without_a_pack_the_comparison_is_inferred_from_the_value(trace):
    score = WORLD.case(0).reports.bureau_score
    checks = check_sources(trace, {"bureau.credit_score": score})
    assert [c.correct for c in checks] == [True]
