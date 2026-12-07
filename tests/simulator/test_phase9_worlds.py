"""The three Phase 9 worlds: deterministic, plausible, a source that degrades on cue,
delayed outcomes, and a true probability of being right that follows from the truth."""

from __future__ import annotations

from datetime import timedelta

import pytest

from simulator.code_review_world import (
    ChangeTruth,
    CodeReviewWorld,
    p_bad,
    p_caught,
    p_defect,
)
from simulator.refund_world import (
    P_HONEST_UNFOUNDED,
    REASONS,
    RefundTruth,
    RefundWorld,
    p_due,
    p_honest,
)
from simulator.support_qa_world import WARRANTIES, SupportWorld

N = 400
WORLDS = [RefundWorld(degrade_at=N // 2), CodeReviewWorld(degrade_at=N // 2),
          SupportWorld(degrade_at=N // 2)]  # fmt: skip


@pytest.mark.parametrize("world", WORLDS, ids=lambda w: type(w).__name__)
def test_cases_are_deterministic_and_independent_of_order(world):
    again = type(world)(degrade_at=N // 2)
    assert world.case(17) == world.case(17) == again.case(17)
    assert world.case(17) != world.case(18)
    assert type(world)(seed=99, degrade_at=N // 2).case(17) != world.case(17)


@pytest.mark.parametrize("world", WORLDS, ids=lambda w: type(w).__name__)
def test_outcomes_are_delayed(world):
    delays = [c.reveal_after for c in map(world.case, range(200)) if c.reveal_after is not None]
    assert delays and all(d >= timedelta(days=1) for d in delays)
    assert len({d.days for d in delays}) > 5  # spread out, so they arrive out of order


@pytest.mark.parametrize("world", WORLDS, ids=lambda w: type(w).__name__)
def test_case_ids_are_unique_and_payloads_carry_revealed_facts(world):
    cases = [world.case(i) for i in range(100)]
    assert len({c.case_id for c in cases}) == 100
    for c in cases[:10]:
        payload = c.outcome_payload()
        assert payload["revealed_facts"] == c.revealed_facts()


# ---------------------------------------------------------------------- refunds


def test_refund_carrier_degrades_on_cue_and_others_do_not():
    w = WORLDS[0]
    before = [w.case(i) for i in range(N // 2)]
    after = [w.case(i) for i in range(N // 2, N)]
    assert not any(c.carrier_degraded for c in before) and all(c.carrier_degraded for c in after)

    def carrier_wrong(cases):
        lost = [c for c in cases if not c.truth.delivered]
        return sum(c.reports.carrier_status == "delivered" for c in lost) / len(lost)

    assert carrier_wrong(before) < 0.15 and 0.35 < carrier_wrong(after) < 0.65

    def risk_wrong(cases):
        return sum(c.reports.risk_refunds_90d != c.truth.refunds_90d for c in cases) / len(cases)

    assert abs(risk_wrong(before) - risk_wrong(after)) < 0.05


def test_refund_records_say_what_the_reports_say():
    c = next(c for c in map(WORLDS[0].case, range(200)) if not c.truth.honest)
    assert c.order_row()["amount"] == c.truth.amount
    assert c.carrier_body()["status"] == c.reports.carrier_status
    assert f"Package received: {c.reports.form_received}" in c.customer_form()
    assert c.risk_body()["refunds_90d"] == c.reports.risk_refunds_90d
    if c.truth.reason == "not_received":
        assert c.reports.form_received == "no" and c.truth.delivered  # the lie


def test_refund_probability_follows_from_the_true_facts():
    def truth(**kw):
        base = dict(honest=True, reason="damaged", delivered=True, refunds_90d=0,
                    amount=50.0, days_since_purchase=10, due=True)  # fmt: skip
        return RefundTruth(**{**base, **kw})

    assert p_due(truth(reason="not_received", delivered=False)) == pytest.approx(
        1 - P_HONEST_UNFOUNDED
    )
    assert p_due(truth(reason="not_received", delivered=True)) == 0.0  # only fraud says so
    assert p_due(truth(days_since_purchase=61)) == 0.0  # outside the window
    assert p_due(truth(refunds_90d=5)) < p_due(truth(refunds_90d=0))  # history is evidence
    assert p_honest("changed_mind", True, 0) == 1.0  # fraudsters never give this reason
    for reason in REASONS:
        assert 0.0 <= p_honest(reason, True, 2) <= 1.0
    c = WORLDS[0].case(3)
    assert c.p_correct("approve") == c.p_due and c.p_correct("deny") == 1 - c.p_due
    assert c.p_correct("escalate_to_human") is None


def test_refund_due_rate_matches_its_probability():
    cases = [WORLDS[0].case(i) for i in range(N)]
    assert sum(c.truth.due for c in cases) / N == pytest.approx(
        sum(c.p_due for c in cases) / N, abs=0.05
    )


# ---------------------------------------------------------------------- code review


def test_ci_degrades_on_cue_and_others_do_not():
    w = WORLDS[1]
    before = [w.case(i) for i in range(N // 2)]
    after = [w.case(i) for i in range(N // 2, N)]
    assert not any(c.ci_degraded for c in before) and all(c.ci_degraded for c in after)

    def ci_wrong(cases):
        return sum(c.reports.ci_failed != c.truth.tests_failed for c in cases) / len(cases)

    assert ci_wrong(before) < 0.08 and 0.25 < ci_wrong(after) < 0.45

    def says_zero(cases):
        return sum(c.reports.description_failed == 0 for c in cases) / len(cases)

    assert abs(says_zero(before) - says_zero(after)) < 0.06


def test_change_risk_and_certainty():
    assert p_defect(500, False, 0.75) > p_defect(20, False, 0.75)
    assert p_defect(100, True, 0.75) > p_defect(100, False, 0.75)
    assert p_defect(100, False, 0.95) < p_defect(100, False, 0.6)
    assert p_caught(0.9) > p_caught(0.6)

    def truth(**kw):
        base = dict(lines_added=80, lines_deleted=20, files_changed=3, migrations=False,
                    coverage=0.8, defective=False, secret=False, tests_failed=0)  # fmt: skip
        return ChangeTruth(**{**base, **kw})

    assert p_bad(truth(tests_failed=2, defective=True)) == 1.0
    assert p_bad(truth(secret=True)) == 1.0
    assert 0 < p_bad(truth()) < p_defect(100, False, 0.8)  # a clean re-run lowers the risk
    assert truth().lines_changed == 100 and truth(secret=True).bad
    c = WORLDS[1].case(5)
    assert c.p_correct("approve") == pytest.approx(1 - c.p_bad)
    assert c.p_correct("deny") == c.p_bad and c.p_correct("escalate_to_human") is None


def test_change_records_and_reveal_timing():
    for c in map(WORLDS[1].case, range(100)):
        assert c.code_host_body()["lines_added"] == c.truth.lines_added
        assert c.ci_output()["failed"] == c.reports.ci_failed
        assert c.scan_output()["secrets"] == c.reports.scan_secrets
        assert f"Tests: {c.reports.description_failed} failing" in c.description()
        days = c.reveal_after.days
        assert (1 <= days <= 14) if c.truth.bad else (14 <= days <= 21)
        if c.reports.ci_failed and not c.ci_degraded:
            assert c.truth.tests_failed or c.reports.ci_failed == 1  # a flaky failure


# ---------------------------------------------------------------------- support answers


def test_catalog_is_fixed_and_plausible():
    w = WORLDS[2]
    assert len(w.products) == 30 and len({p.sku for p in w.products}) == 30
    assert all(p.warranty_months in WARRANTIES for p in w.products)
    assert 1 <= sum(p.recalled for p in w.products) <= 3
    assert SupportWorld().products == w.products  # the catalog depends on the seed only


def test_catalog_degrades_on_cue_and_the_manual_does_not():
    w = WORLDS[2]
    before = [w.case(i) for i in range(N // 2)]
    after = [w.case(i) for i in range(N // 2, N)]
    assert all(c.catalog_degraded for c in after) and not any(c.catalog_degraded for c in before)

    def wrong(cases, months):
        seen = [(c, m) for c in cases if (m := months(c)) is not None]
        return sum(m != c.product.warranty_months for c, m in seen) / len(seen)

    def catalog(c):
        return None if c.catalog is None else c.catalog["warranty_months"]

    def manual(c):
        return c.manual_months

    assert wrong(before, catalog) < 0.06 and 0.15 < wrong(after, catalog) < 0.35
    assert abs(wrong(before, manual) - wrong(after, manual)) < 0.06


def test_support_records_and_partial_feedback():
    cases = [WORLDS[2].case(i) for i in range(N)]
    share = sum(c.reveal_after is not None for c in cases) / N
    assert 0.55 < share < 0.75
    c = next(c for c in cases if c.manual_months is not None and c.forum_months is not None)
    assert f"Warranty: {c.manual_months} months" in c.manual_passage()
    assert f"warranty is {c.forum_months} months" in c.forum_post()
    assert c.product.name in c.question()
    none = next(c for c in cases if c.manual_months is None and c.forum_months is None)
    assert none.manual_passage() is None and none.forum_post() is None
    assert c.answer_correct(c.product.warranty_months) is True
    assert c.answer_correct(c.product.warranty_months + 12) is False
    assert c.answer_correct(None) is None
    assert c.revealed_facts() == {"product.warranty_months": c.product.warranty_months}
