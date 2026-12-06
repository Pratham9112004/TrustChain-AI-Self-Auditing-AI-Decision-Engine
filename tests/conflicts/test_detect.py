"""Conflicting evidence across sources, and its reliability-weighted resolution.

Priors used throughout (tests/policy/builders.py): receipt 0.8 (odds 4), expense DB 0.9
(odds 9), approvals API 0.95 (odds 19); an undeclared source type has 0.5 (odds 1).
"""

from __future__ import annotations

import math

import pytest

from core.conflicts.detect import (
    METHOD,
    basis_weight,
    detect_conflicts,
    softmax,
    split_into_sides,
)
from core.contracts import BlockerCode, Decision, finding_blockers
from core.evidence.reliability import SourceRegistry
from core.verification.pack import VerificationPack
from tests.policy.builders import HASH, REGISTRY, Case

PACK = VerificationPack.from_mapping(
    {
        "pack": "t",
        "task_kinds": ["demo"],
        "fields": {
            "x.amount": {"type": "number", "tolerance": {"abs": 0.005}},
            "x.note": {"type": "text"},
            "x.name": {"type": "entity", "aliases": {"Acme": ["Acme Corp Intl"]}},
        },
    }
)


def detect(case: Case, *, margin: float = 0.5, decisive=(), registry=REGISTRY, pack=PACK):
    return detect_conflicts(
        case.usable(),
        pack=pack,
        registry=registry,
        min_margin=margin,
        decisive_fields=decisive,
        proposal_hash=HASH,
    )


def receipt_vs_db(receipt: float = 430.5, db: float = 400.0) -> Case:
    case = Case()
    case.obs("obs_r", "x.amount", receipt, source="src_receipt", stype="receipt", unit="EUR")
    case.obs("obs_d", "x.amount", db, source="src_db", stype="db", unit="EUR")
    return case


# ---------------------------------------------------------------------- detection


def test_agreeing_sources_are_no_conflict():
    assert detect(receipt_vs_db(430.5, 430.5)) == ()


def test_values_within_tolerance_agree():
    assert detect(receipt_vs_db(430.5, 430.504)) == ()


def test_unresolved_conflict_when_the_reliability_margin_is_not_clear():
    """Acceptance: receipt (odds 4) vs expense DB (odds 9): shares 4/13 and 9/13, a margin
    of 5/13 = 0.385 < 0.5, so the auditor does not pick a side and the conflict blocks."""
    (cf,) = detect(receipt_vs_db())
    assert not cf.resolved
    assert [s.claim_ids for s in cf.sides] == [("obs_d",), ("obs_r",)]
    assert [s.share for s in cf.sides] == pytest.approx([9 / 13, 4 / 13])
    assert [s.weight for s in cf.sides] == pytest.approx([math.log(9), math.log(4)])
    assert cf.min_margin == 0.5
    assert "margin 0.38 < 0.5: unresolved" in cf.description
    assert cf.description.startswith("x.amount: db says 400.0 EUR (share 0.69); receipt says")
    blockers = finding_blockers(
        proposed_decision=Decision.APPROVE,
        policy_results=(),
        conflicts=(cf,),
        missing_info=(),
        verifications=(),
        omissions=(),
        unresolved_refs=(),
    )
    assert [b.key for b in blockers] == [("unresolved_conflict", cf.id)]


def test_clear_margin_resolves_to_the_stronger_side():
    case = Case()
    case.obs("obs_r", "x.amount", 430.5, source="src_receipt", stype="receipt")
    case.obs("obs_a", "x.amount", 400.0, source="src_api", stype="api")
    (cf,) = detect(case)  # odds 19 vs 4: shares 0.826 / 0.174
    assert cf.resolved
    assert cf.resolution.chosen_claim_id == "obs_a"
    assert cf.resolution.method == METHOD
    assert "hand-set priors, not calibrated" in cf.resolution.rationale
    assert cf.rejected_claim_ids == ("obs_r",)


def test_a_stricter_margin_leaves_the_same_vote_unresolved():
    case = Case()
    case.obs("obs_r", "x.amount", 430.5, source="src_receipt", stype="receipt")
    case.obs("obs_a", "x.amount", 400.0, source="src_api", stype="api")
    (cf,) = detect(case, margin=0.7)
    assert not cf.resolved


def test_two_agreeing_sources_outweigh_one_stronger_source():
    case = receipt_vs_db()
    case.obs("obs_r2", "x.amount", 400.0, source="src_api", stype="api")
    (cf,) = detect(case)  # db + api (odds 9 * 19 = 171) vs receipt (odds 4)
    assert cf.resolved
    assert cf.sides[0].claim_ids == ("obs_d", "obs_r2")
    assert cf.sides[0].source_ids == ("src_api", "src_db")
    assert cf.sides[0].share == pytest.approx(171 / 175)


def test_a_source_counts_once_however_many_readings_it_gives():
    case = receipt_vs_db()
    case.obs("obs_r2", "x.amount", 430.5, source="src_receipt", stype="receipt")
    (cf,) = detect(case)
    receipt_side = cf.side_of("obs_r")
    assert receipt_side.claim_ids == ("obs_r", "obs_r2")
    assert receipt_side.weight == pytest.approx(math.log(4))  # not log(16)


def test_a_source_without_a_declared_prior_never_tips_the_vote():
    case = Case()
    case.obs("obs_r", "x.amount", 430.5, source="src_receipt", stype="receipt")
    case.obs("obs_s", "x.amount", 400.0, source="src_scan", stype="scan")
    (cf,) = detect(case)
    assert cf.side_of("obs_s").weight == 0.0
    assert cf.resolved  # odds 4 vs 1: 0.8 vs 0.2, margin 0.6
    assert cf.resolution.chosen_claim_id == "obs_r"


def test_without_priors_nothing_can_be_resolved():
    (cf,) = detect(receipt_vs_db(), registry=SourceRegistry())
    assert [s.share for s in cf.sides] == [0.5, 0.5]
    assert not cf.resolved


def test_a_tie_is_never_broken():
    case = Case()
    case.obs("obs_1", "x.amount", 1.0, source="src_a", stype="receipt")
    case.obs("obs_2", "x.amount", 2.0, source="src_b", stype="receipt")
    (cf,) = detect(case, margin=0.0)
    assert not cf.resolved


def test_three_way_conflict_lists_sides_strongest_first():
    case = receipt_vs_db()
    case.obs("obs_a", "x.amount", 380.0, source="src_api", stype="api")
    (cf,) = detect(case)
    assert [s.value for s in cf.sides] == [380.0, 400.0, 430.5]
    assert len(cf.claim_ids) == 3


def test_a_unit_mismatch_is_a_conflict():
    case = Case()
    case.obs("obs_r", "x.amount", 430.5, source="src_receipt", stype="receipt", unit="EUR")
    case.obs("obs_d", "x.amount", 430.5, source="src_db", stype="db", unit="USD")
    (cf,) = detect(case)
    assert {s.unit for s in cf.sides} == {"EUR", "USD"}


def test_entity_aliases_are_not_a_conflict():
    case = Case()
    case.obs("obs_r", "x.name", "Acme", source="src_receipt", stype="receipt")
    case.obs("obs_d", "x.name", "Acme Corp Intl", source="src_db", stype="db")
    assert detect(case) == ()


def test_free_text_is_never_split():
    case = Case()
    case.obs("obs_r", "x.note", "late check-out", source="src_receipt", stype="receipt")
    case.obs("obs_d", "x.note", "early check-in", source="src_db", stype="db")
    assert detect(case) == ()


def test_without_a_pack_types_are_inferred_from_the_values():
    assert len(detect(receipt_vs_db(), pack=None)) == 1


def test_severity_marks_decisive_fields():
    assert detect(receipt_vs_db())[0].severity == 0.5
    assert detect(receipt_vs_db(), decisive={"x.amount"})[0].severity == 1.0


def test_conflict_ids_are_deterministic():
    assert detect(receipt_vs_db())[0].id == detect(receipt_vs_db())[0].id


# ---------------------------------------------------------------------- agent claims


def test_a_supported_agent_claim_joins_the_side_it_agrees_with():
    case = receipt_vs_db()
    case.agent("clm_x", "x.amount", 430.5, unit="EUR", checked_against="obs_r")
    (cf,) = detect(case)
    assert cf.side_of("clm_x") is cf.side_of("obs_r")
    assert cf.side_of("obs_r").weight == pytest.approx(math.log(4))  # adds no new basis


def test_an_unverified_agent_claim_is_never_part_of_a_conflict():
    case = receipt_vs_db()
    case.agent("clm_x", "x.amount", 999.0, status="unsupported")
    (cf,) = detect(case)
    assert "clm_x" not in cf.claim_ids


def test_an_agent_claim_on_the_losing_side_of_a_resolved_conflict_blocks():
    case = Case()
    case.obs("obs_r", "x.amount", 430.5, source="src_receipt", stype="receipt")
    case.obs("obs_a", "x.amount", 400.0, source="src_api", stype="api")
    case.agent("clm_x", "x.amount", 430.5, checked_against="obs_r")
    (cf,) = detect(case)
    assert cf.resolved and "clm_x" in cf.rejected_claim_ids
    blockers = finding_blockers(
        proposed_decision=Decision.APPROVE,
        policy_results=(),
        conflicts=(cf,),
        missing_info=(),
        verifications=(),
        omissions=(),
        unresolved_refs=(),
    )
    assert [b.code for b in blockers] == [BlockerCode.CLAIM_OUTWEIGHED]


def test_a_quoted_agent_claim_is_evidence_from_its_quote_source():
    """A claim checked against a verbatim quote (no observation) counts as a reading."""
    case = Case()
    case.obs("obs_d", "x.amount", 400.0, source="src_db", stype="db")
    case.agent("clm_q", "x.amount", 430.5, quoted_from=("src_receipt", "receipt"))
    (cf,) = detect(case)
    assert cf.side_of("clm_q").source_ids == ("src_receipt",)
    assert cf.side_of("clm_q").weight == pytest.approx(math.log(4))


# ---------------------------------------------------------------------- derived values


def test_a_derived_value_rests_on_all_its_inputs_at_once():
    """Derived from receipt (0.8) and API (0.95): right only if both are, r = 0.76."""
    case = Case()
    case.obs("obs_amt", "x.base", 100.0, source="src_receipt", stype="receipt")
    case.obs("obs_rate", "x.rate", 1.1, source="src_api", stype="api")
    case.derived("obs_usd", "x.usd", 110.0, ["obs_amt", "obs_rate"])
    case.obs("obs_tool", "x.usd", 120.0, source="src_db", stype="db")
    (cf,) = detect(case, pack=None)
    assert cf.side_of("obs_usd").source_ids == ("src_api", "src_receipt")
    r = 0.8 * 0.95
    assert cf.side_of("obs_usd").weight == pytest.approx(math.log(r / (1 - r)))


# ---------------------------------------------------------------------- the arithmetic


def test_basis_weight_is_the_log_odds_of_every_source_being_right():
    case = receipt_vs_db()
    usable = case.usable()
    assert basis_weight(frozenset({"src_receipt"}), usable, REGISTRY) == pytest.approx(math.log(4))
    both = basis_weight(frozenset({"src_receipt", "src_db"}), usable, REGISTRY)
    assert both == pytest.approx(math.log(0.72 / 0.28))


def test_softmax_is_shift_invariant_and_sums_to_one():
    assert softmax([0.0, 0.0]) == [0.5, 0.5]
    assert softmax([1000.0, 1000.0 - math.log(3)]) == pytest.approx([0.75, 0.25])
    assert sum(softmax([1.0, 2.0, 3.0])) == pytest.approx(1.0)


def test_split_is_greedy_on_the_first_member():
    case = Case()
    a = case.obs("obs_a", "x.amount", 1.0)
    b = case.obs("obs_b", "x.amount", 1.004)
    c = case.obs("obs_c", "x.amount", 1.008)  # within 0.005 of b, not of a
    sides = split_into_sides([a, b, c], PACK)
    assert [[x.id for x in s] for s in sides] == [["obs_a", "obs_b"], ["obs_c"]]
