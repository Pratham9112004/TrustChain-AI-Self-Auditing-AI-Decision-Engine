"""The layered claim verifier, end to end through the pipeline (ADR-021).

Includes the Phase 3 acceptance cases: planted fabrications are UNSUPPORTED, planted
contradictions are CONTRADICTED, and each result records the layer and method used.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from core.contracts import (
    StepKind,
    UnsupportedReason,
    VerificationLayer,
    VerificationStatus,
)
from core.engine.stages import ClaimVerifier
from core.verification.llm import LLMEntailmentVerifier, MockLLM
from tests.verification.builders import (
    PACKS,
    RECORDS,
    audit,
    case,
    clm,
    pointer,
    receipt,
    total,
    verify,
    with_receipt,
)

S = VerificationStatus
R = UnsupportedReason
DET = VerificationLayer.DETERMINISTIC


def one(*claims, **kw):
    vs = verify(*claims, **kw)
    return vs[claims[0]["id"]]


# ---------------------------------------------------------------------- acceptance: fabrications


@pytest.mark.parametrize(
    "cites, reason",
    [
        ([{"ghost": "ev_invented_receipt"}], R.NO_RESOLVABLE_CITATION),  # cites nothing real
        ([receipt(contains="Paid by card")], R.CITATION_SILENT),  # real but silent evidence
        ([receipt(contains="Room, 2 nights")], R.AMBIGUOUS_EXCERPT),  # numbers, none of them it
    ],
)
def test_planted_fabricated_claims_are_unsupported(cites, reason):
    v = one(clm("clm_fab", "expense.amount", 999.0, *cites))
    assert v.status is S.UNSUPPORTED
    assert v.reason is reason
    assert v.layer is DET
    assert v.observation_ids == v.citations == ()


def test_known_weakness_a_lone_unrelated_number_reads_as_a_contradiction():
    """Without a field map, the one number in an excerpt is taken as the claimed value.

    Citing "Receipt no. R-26639" for a made-up total gives CONTRADICTED, not UNSUPPORTED.
    Never SUPPORTED, so no fabrication gets through, but the reason is wrong. Kept as a
    test so a fix shows up; listed in the eval report's limits.
    """
    v = one(clm("clm_fab", "expense.amount", 999.0, receipt(contains="Receipt no.")))
    assert (v.status, v.method) == (S.CONTRADICTED, "claim_guided_parse")
    assert [q.quote for q in v.citations] == ["26639"]


def test_citing_the_wrong_field_is_caught_by_the_field_map():
    """The city-tax line holds expense.city_tax; it cannot back a claim about the total."""
    v = one(clm("clm_tax_as_total", "expense.amount", 32.5, receipt(contains="City tax")))
    assert (v.status, v.reason, v.method) == (
        S.UNSUPPORTED,
        R.CITATION_OTHER_FIELD,
        "field_map_match",
    )
    assert "expense.city_tax" in v.explanation


# ---------------------------------------------------------------------- acceptance: contradictions


@pytest.mark.parametrize(
    "field, value, cites, unit",
    [
        ("expense.amount", 450.0, [total()], None),  # value
        ("expense.amount", 412.5, [total()], "USD"),  # unit (no FX conversion is assumed)
        ("expense.date", "2026-11-29", [receipt(contains="Date:")], None),  # date
        ("expense.merchant", "Grand Plaza Hotel", [receipt(contains="Merchant:")], None),  # entity
        ("expense.manager_approved", False, [pointer("approval", "/body/decision")], None),
        ("expense.category", "travel", [pointer("row", "/category")], None),  # string
    ],
)
def test_planted_contradictions_are_contradicted(field, value, cites, unit):
    extra = {"unit": unit} if unit else {}
    v = one(clm("clm_x", field, value, *cites, **extra))
    assert v.status is S.CONTRADICTED
    assert v.reason is None
    assert v.method == "field_map_match"
    assert v.observation_ids  # rests on the auditor's own reading


def test_one_disagreeing_citation_is_never_outvoted():
    receipt_says_450 = with_receipt("Total: 450.00 EUR\n")
    v = one(
        clm("clm_amount", "expense.amount", 412.5, total(), pointer("row", "/amount")),
        records=receipt_says_450,
    )
    assert v.status is S.CONTRADICTED
    assert len(v.observation_ids) == 1  # only the disagreeing reading is the basis
    assert "other cited evidence agrees" in v.explanation


# ---------------------------------------------------------------------- supported + tolerances


def test_true_claims_are_supported_by_the_auditors_own_observations():
    vs = verify(
        clm("clm_amount", "expense.amount", 412.5, total(), pointer("row", "/amount"), unit="EUR"),
        clm("clm_date", "expense.date", "2026-11-28", receipt(contains="Date:")),
        clm(
            "clm_merchant",
            "expense.merchant",
            "Example Hotels Berlin GmbH",
            receipt(contains="Merchant:"),
        ),
        clm("clm_ok", "expense.manager_approved", True, pointer("approval", "/body/decision")),
        clm("clm_cat", "expense.category", "LODGING", pointer("row", "/category")),
    )
    for v in vs.values():
        assert (v.status, v.layer, v.method) == (S.SUPPORTED, DET, "field_map_match"), v
        assert v.observation_ids and not v.citations
    assert len(vs["clm_amount"].observation_ids) == 2


@pytest.mark.parametrize("value, status", [(412.504, S.SUPPORTED), (412.506, S.CONTRADICTED)])
def test_number_tolerance_applies_on_both_sides_of_the_threshold(value, status):
    assert one(clm("clm_amount", "expense.amount", value, total())).status is status


def test_a_comma_grouped_total_is_read():
    v = one(
        clm("clm_amount", "expense.amount", 6250.0, total()),
        records=with_receipt("Total: 6,250.00 EUR\n"),
    )
    assert v.status is S.SUPPORTED


def test_a_european_formatted_total_is_unparseable_not_guessed():
    """The field map knows the line is the total; the matcher refuses to guess 1.234,50."""
    v = one(
        clm("clm_amount", "expense.amount", 1234.5, total()),
        records=with_receipt("Total: 1.234,50 EUR\n"),
    )
    assert (v.status, v.reason) == (S.UNSUPPORTED, R.UNPARSEABLE)


def test_an_unparseable_claimed_value_is_unsupported():
    v = one(clm("clm_amount", "expense.amount", "about four hundred", total()))
    assert (v.status, v.reason, v.method) == (S.UNSUPPORTED, R.UNPARSEABLE, "no_check")


# ---------------------------------------------------------------------- derived claims


def _fx_claims(usd: float, *, rate_cite=None, derivation="fx_convert_v1"):
    return (
        clm(
            "clm_usd",
            "expense.amount_usd",
            usd,
            derived_from=["clm_amount", "clm_rate"],
            derivation=derivation,
        ),
        clm("clm_amount", "expense.amount", 412.5, total()),
        clm("clm_rate", "expense.fx_rate_eur_usd", 1.08, rate_cite or pointer("fx", "/rate")),
    )


@pytest.mark.parametrize("usd, status", [(445.5, S.SUPPORTED), (460.0, S.CONTRADICTED)])
def test_derived_claims_are_recomputed_from_the_auditors_observations(usd, status):
    v = one(*_fx_claims(usd))
    assert (v.status, v.method) == (status, "derivation_recompute")
    (obs,) = v.observation_ids
    assert obs.startswith("obs_")


@pytest.mark.parametrize(
    "amount_cite, amount, usd, status",
    [
        (total(), 412.5, 445.5, S.SUPPORTED),  # the receipt's reading, recomputed
        (pointer("row", "/amount"), 400.0, 432.0, S.SUPPORTED),  # the DB row's reading
        (pointer("row", "/amount"), 400.0, 445.5, S.CONTRADICTED),  # mixes the two
    ],
)
def test_with_disagreeing_inputs_a_derived_claim_is_checked_against_its_own_readings(
    amount_cite, amount, usd, status
):
    """The DB row says 400.0 EUR, the receipt 412.50: there is one recomputed USD amount
    per reading, and the claim is compared with the one built from what supported it."""
    records = deepcopy(RECORDS)
    records[1]["row"]["amount"] = 400.0
    claims = (
        clm(
            "clm_usd",
            "expense.amount_usd",
            usd,
            derived_from=["clm_amount", "clm_rate"],
            derivation="fx_convert_v1",
        ),
        clm("clm_amount", "expense.amount", amount, amount_cite),
        clm("clm_rate", "expense.fx_rate_eur_usd", 1.08, pointer("fx", "/rate")),
    )
    vs = verify(*claims, records=records)
    assert vs["clm_amount"].status is S.SUPPORTED
    assert vs["clm_usd"].status is status


def test_a_derived_claim_with_an_unsupported_input_is_unsupported():
    v = one(*_fx_claims(445.5, rate_cite={"ghost": "ev_rate"}))
    assert v.reason is R.DERIVATION_INPUT_UNSUPPORTED


def test_an_unknown_derivation_is_unsupported():
    v = one(*_fx_claims(445.5, derivation="magic_v1"))
    assert v.reason is R.DERIVATION_UNKNOWN


def test_a_derivation_over_the_wrong_fields_is_unsupported():
    claims = (
        clm(
            "clm_usd",
            "expense.amount_usd",
            445.5,
            derived_from=["clm_amount", "clm_tax"],
            derivation="fx_convert_v1",
        ),
        clm("clm_amount", "expense.amount", 412.5, total()),
        clm("clm_tax", "expense.city_tax", 32.5, receipt(contains="City tax")),
    )
    v = one(*claims)
    assert v.reason is R.DERIVATION_UNKNOWN
    assert "computes expense.amount_usd from" in v.explanation


def test_a_derivation_the_auditor_cannot_recompute_is_unsupported():
    """Both inputs are supported, but the rate only by a claim-guided parse of a memo:
    the auditor never *observed* it, so it has nothing of its own to recompute from."""
    no_fx_tool = [r for r in RECORDS if r["key"] != "fx"]
    memo = {"key": "memo", "adapter": "text", "source_type": "memo", "text": "Rate used: 1.08\n"}
    vs = verify(
        *_fx_claims(445.5, rate_cite={"record": "memo", "contains": "Rate used"}),
        records=[*no_fx_tool, memo],
    )
    assert vs["clm_rate"].status is S.SUPPORTED
    assert vs["clm_usd"].reason is R.DERIVATION_NOT_RECOMPUTABLE


def test_a_derived_claim_with_an_unreadable_value_is_unparseable():
    v = one(*_fx_claims("a lot of dollars"))
    assert (v.reason, v.method) == (R.UNPARSEABLE, "derivation_recompute")
    assert "Cannot compare" in v.explanation


# ---------------------------------------------------------------------- claim-guided parse


def test_unmapped_excerpts_are_checked_by_a_claim_guided_parse_with_a_quote():
    records = [
        *RECORDS,
        {
            "key": "memo",
            "adapter": "text",
            "source_type": "memo",
            "text": "Approved budget for the offsite: 500 EUR\n",
        },
    ]
    v = one(
        clm("clm_budget", "expense.budget", 500, {"record": "memo", "contains": "budget"}),
        records=records,
    )
    assert (v.status, v.method) == (S.SUPPORTED, "claim_guided_parse")
    assert v.observation_ids == ()  # the agent labelled this field, so it is no observation
    (q,) = v.citations
    assert q.quote == "500"


MEMO = {
    "key": "memo",
    "adapter": "text",
    "source_type": "memo",
    "text": "Stayed at Example Hotel Berlin from 28 Nov 2026.\nCategory: lodging\n",
}
FLAGS = {
    "key": "flags",
    "adapter": "db_row",
    "table": "expense_flags",
    "pk_columns": ["claim_id"],
    "row": {"claim_id": "EXP-T1", "within_budget": "yes"},
}


def _memo(contains="Stayed"):
    return {"record": "memo", "contains": contains}


@pytest.mark.parametrize(
    "field, value, cite, status, quote",
    [
        ("expense.date", "2026-11-28", _memo(), S.SUPPORTED, "28 Nov 2026"),
        ("expense.date", "2026-11-27", _memo(), S.CONTRADICTED, "28 Nov 2026"),
        (
            "expense.merchant",
            "Example Hotels Berlin GmbH",
            _memo(),
            S.SUPPORTED,
            "Example Hotel Berlin",
        ),  # found through the pack's alias group
        ("expense.category", "lodging", _memo("Category"), S.SUPPORTED, "lodging"),
        (
            "expense.within_budget",
            True,
            {"record": "flags", "pointer": "/within_budget"},
            S.SUPPORTED,
            "yes",
        ),
        (
            "expense.within_budget",
            False,
            {"record": "flags", "pointer": "/within_budget"},
            S.CONTRADICTED,
            "yes",
        ),
    ],
)
def test_claim_guided_parse_by_type(field, value, cite, status, quote):
    v = one(clm("clm_x", field, value, cite), records=[*RECORDS, MEMO, FLAGS])
    assert (v.status, v.method) == (status, "claim_guided_parse")
    assert [q.quote for q in v.citations] == [quote]


def test_claim_guided_parse_finds_nothing_to_say():
    vs = verify(
        clm("clm_m", "expense.merchant", "Grand Plaza", _memo("Category")),
        clm("clm_d", "expense.date", "2026-11-28", _memo("Category")),
        clm("clm_b", "expense.within_budget", True, _memo("Category")),
        records=[*RECORDS, MEMO, FLAGS],
    )
    assert {k: v.reason for k, v in vs.items()} == {
        "clm_m": R.CITATION_SILENT,
        "clm_d": R.CITATION_SILENT,
        "clm_b": R.CITATION_SILENT,
    }
    assert "does not name 'Grand Plaza'" in vs["clm_m"].explanation
    assert "is not a yes/no value" in vs["clm_b"].explanation


LOAN_ROW = {
    "key": "app",
    "adapter": "db_row",
    "table": "loan_applications",
    "pk_columns": ["application_id"],
    "row": {"application_id": "APP-T1", "purpose": "Refinance the delivery van", "currency": "USD"},
}


def test_a_mapped_free_text_field_goes_to_the_llm_with_the_mapped_excerpt():
    claim = clm("clm_purpose", "loan.purpose", "Vehicle refinancing", pointer("app", "/purpose"))
    c = case(claim, records=[LOAN_ROW], task_kind="loan_underwriting")
    ev = c.proposal.claims[0].evidence_ids[0]
    llm = MockLLM(
        {
            "clm_purpose": {
                "status": "supported",
                "citations": [{"evidence_id": ev, "quote": "Refinance the delivery van"}],
                "rationale": "same",
            }
        }
    )
    v = audit(c, free_text=LLMEntailmentVerifier(llm)).trace.verification_of("clm_purpose")
    assert (v.status, v.layer) == (S.SUPPORTED, VerificationLayer.LLM)
    assert len(llm.requests) == 1


# ---------------------------------------------------------------------- free text (Layer 2)


def _purpose(value="Team offsite in Hamburg"):
    return clm("clm_purpose", "expense.purpose", value, receipt(contains="Purpose:"))


def test_free_text_without_a_verifier_stays_unsupported():
    v = one(_purpose())
    assert (v.status, v.reason) == (S.UNSUPPORTED, R.CITATION_SILENT)
    assert "no free-text verifier" in v.explanation


def test_mock_llm_abstains_by_default():
    v = one(_purpose(), free_text=LLMEntailmentVerifier(MockLLM()))
    assert (v.status, v.reason, v.layer) == (S.UNSUPPORTED, R.LLM_ABSTAINED, VerificationLayer.LLM)
    assert v.method == "llm_entailment" and v.method_version == "entailment_v1"


def test_an_llm_supported_answer_with_a_valid_span_is_recorded_with_its_citation():
    ev = case(_purpose()).proposal.claims[0].evidence_ids[0]
    llm = MockLLM(
        {
            "clm_purpose": {
                "status": "supported",
                "citations": [{"evidence_id": ev, "quote": "Quarterly team offsite, Hamburg"}],
                "rationale": "Same trip.",
            }
        }
    )
    v = one(_purpose(), free_text=LLMEntailmentVerifier(llm))
    assert (v.status, v.layer) == (S.SUPPORTED, VerificationLayer.LLM)
    (q,) = v.citations
    assert q.evidence_id == ev and q.quote == "Quarterly team offsite, Hamburg"
    assert v.observation_ids == ()
    (request,) = llm.requests
    assert ev in request.messages[0].content  # it saw only the cited excerpt
    assert "Room, 2 nights" not in request.messages[0].content


def test_a_fake_span_from_the_llm_is_rejected():
    ev = case(_purpose()).proposal.claims[0].evidence_ids[0]
    llm = MockLLM(
        {
            "clm_purpose": {
                "status": "supported",
                "citations": [
                    {"evidence_id": ev, "quote": "Team offsite in Hamburg, approved by CFO"}
                ],
                "rationale": "It says so.",
            }
        }
    )
    v = one(_purpose(), free_text=LLMEntailmentVerifier(llm))
    assert (v.status, v.reason) == (S.UNSUPPORTED, R.LLM_CITATION_INVALID)
    assert v.citations == ()


def test_the_llm_is_never_asked_about_numbers_or_dates():
    llm = MockLLM()
    one(
        clm("clm_fab", "expense.amount", 999.0, receipt(contains="Paid by card")),
        free_text=LLMEntailmentVerifier(llm),
    )
    assert llm.requests == []


def test_the_llm_cannot_override_the_deterministic_layer():
    llm = MockLLM(default={"status": "supported", "citations": [], "rationale": "trust me"})
    v = one(
        clm("clm_x", "expense.merchant", "Grand Plaza Hotel", receipt(contains="Merchant:")),
        free_text=LLMEntailmentVerifier(llm),
    )
    assert v.status is S.CONTRADICTED and v.layer is DET
    assert llm.requests == []


# ---------------------------------------------------------------------- the stage


def test_the_stage_records_versions_and_a_summary():
    c = case(_purpose(), clm("clm_amount", "expense.amount", 412.5, total()))
    t = audit(c, free_text=LLMEntailmentVerifier(MockLLM())).trace
    assert t.component_versions.verifier == "layered_verifier@1.0.0"
    assert t.component_versions.llm == "mock:mock-llm-1@entailment_v1"
    assert t.component_versions.verification_pack.startswith("expense@")
    step = next(s for s in t.steps if s.kind is StepKind.VERIFY_CLAIMS)
    assert step.summary.startswith(
        "Verified 2 claim(s): 1 supported, 0 contradicted, 1 unsupported"
    )
    assert "1 decided by the LLM layer" in step.summary


def test_without_a_pack_the_stage_says_so():
    t = audit(case(clm("clm_amount", "expense.amount", 412.5, total())), packs=None).trace
    step = next(s for s in t.steps if s.kind is StepKind.VERIFY_CLAIMS)
    assert "No verification pack" in step.summary and "No free-text verifier" in step.summary
    assert t.component_versions.verification_pack is None
    assert t.verification_of("clm_amount").method == "claim_guided_parse"


def test_a_task_kind_with_no_pack_gets_none():
    t = audit(case(clm("clm_amount", "expense.amount", 412.5, total()), task_kind="other")).trace
    assert t.component_versions.verification_pack is None
    assert PACKS.for_task("other") is None


def test_verifier_component_tag_follows_the_free_text_verifier():
    assert ClaimVerifier().component_tag is None
    tagged = ClaimVerifier(LLMEntailmentVerifier(MockLLM(model="m")))
    assert tagged.component_tag == "mock:m@entailment_v1"
