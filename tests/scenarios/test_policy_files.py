"""The conflicting and thin ``select_service`` files: every planted policy result,
conflict, outweighed claim and missing item comes out."""

from __future__ import annotations

import pytest

from core.contracts import AuditedDecision, BlockerCode, VerdictCode
from tests.kit.service import EXPECTED, run_policy


@pytest.fixture(scope="module")
def results():
    return run_policy()


def outweighed(result: AuditedDecision) -> list[str]:
    return sorted(
        {c for cf in result.trace.conflicts for c in cf.rejected_claim_ids}
        & {c.id for c in result.trace.proposal.claims}
    )


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_every_finding_is_the_one_planted(results, name):
    want, t = EXPECTED[name], results[name].trace
    assert {r.rule_id: r.status.value for r in t.policy_results} == want["rules"]
    assert {f: cf.resolved for cf in t.conflicts for f in cf.fields} == want["conflicts"]
    assert outweighed(results[name]) == want["outweighed"]
    assert [(m.rank, m.field, m.reason.value) for m in t.missing_info] == want["missing"]


def test_the_registry_outweighs_the_self_reported_cost_and_the_share_follows(results):
    t = results["A"].trace
    by_field = {cf.fields[0]: cf for cf in t.conflicts}
    cost, share = by_field["service.monthly_cost"], by_field["service.cost_share"]
    assert cost.sides[0].value == 2400 and cost.sides[0].share == pytest.approx(19 / 20.5)
    assert share.sides[0].value == pytest.approx(0.4615)
    assert share.resolution.chosen_claim_id in {o.id for o in t.observations}
    codes = {b.code for b in t.verdict.blockers}
    assert {BlockerCode.CLAIM_OUTWEIGHED, BlockerCode.POLICY_DENY} <= codes


def test_the_vendor_dispute_is_left_unresolved_on_a_thin_margin(results):
    t = results["A"].trace
    (vendor,) = (cf for cf in t.conflicts if cf.fields == ("service.vendor",))
    assert not vendor.resolved
    assert vendor.resolution is None
    assert "margin 0.45 < 0.5: unresolved" in vendor.description


def test_the_agents_own_share_claim_is_supported_by_its_own_reading(results):
    """Verification says the agent computed correctly from what it cited; the conflict
    stage says what it cited lost the vote. Both are in the trace."""
    t = results["A"].trace
    assert t.verification_of("clm_share").status.value == "supported"
    assert "clm_share" in outweighed(results["A"])


def test_the_thin_file_report_is_ranked_by_what_it_would_clear(results):
    items = results["B"].trace.missing_info
    assert [len(m.would_clear) for m in items] == [4, 2, 2, 0]
    assert items[0].suggested_sources == ("doc.requirements",)
    assert not any(m.unblocks for m in items)


def test_the_forbidden_deep_scan_blocks_case_a_and_the_thin_file_escalates(results):
    a, b = results["A"], results["B"]
    assert a.verdict is VerdictCode.BLOCK and not a.may_execute
    deny = [x for x in a.trace.verdict.blockers if x.code is BlockerCode.POLICY_DENY]
    assert deny, "case A must be blocked by a violated hard rule"
    assert b.verdict is VerdictCode.ESCALATE_TO_HUMAN
    assert all(x.level.value == "escalate" for x in b.trace.verdict.blockers)
