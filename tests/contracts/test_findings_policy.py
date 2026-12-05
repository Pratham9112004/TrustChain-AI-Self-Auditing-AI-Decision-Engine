"""ClaimVerification, Conflict, MissingInfo, PolicyRule, PolicyResult, confidence."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.contracts import (
    ClaimVerification,
    ConfidenceBreakdown,
    Conflict,
    EvidenceQuote,
    MissingInfo,
    Omission,
    PolicyResult,
    PolicyRule,
)

# ---------------------------------------------------------------------- verification

CV = {
    "id": "cv_1",
    "claim_id": "clm_x",
    "layer": "deterministic",
    "method": "exact",
    "method_version": "1",
    "explanation": "e",
}
QUOTE = {"evidence_id": "ev_1", "start": 7, "end": 13, "quote": "412.50"}


@pytest.mark.parametrize("status", ["supported", "contradicted"])
def test_decisive_verification_needs_observations_or_citations(status):
    with pytest.raises(ValidationError, match=f"{status} needs observation_ids or citations"):
        ClaimVerification.model_validate({**CV, "status": status})
    ClaimVerification.model_validate({**CV, "status": status, "observation_ids": ["obs_x"]})
    ClaimVerification.model_validate(
        {**CV, "status": status, "checked_evidence_ids": ["ev_1"], "citations": [QUOTE]}
    )


@pytest.mark.parametrize("status", ["supported", "contradicted"])
def test_decisive_verification_has_no_reason(status):
    with pytest.raises(ValidationError, match="reason is given exactly when"):
        ClaimVerification.model_validate(
            {**CV, "status": status, "observation_ids": ["obs_x"], "reason": "citation_silent"}
        )


def test_unsupported_needs_a_reason_and_no_grounds():
    with pytest.raises(ValidationError, match="reason is given exactly when"):
        ClaimVerification.model_validate({**CV, "status": "unsupported"})
    with pytest.raises(ValidationError, match="no observations or citations"):
        ClaimVerification.model_validate(
            {
                **CV,
                "status": "unsupported",
                "reason": "citation_silent",
                "observation_ids": ["obs_x"],
            }
        )
    ClaimVerification.model_validate(
        {
            **CV,
            "status": "unsupported",
            "reason": "citation_silent",
            "checked_evidence_ids": ["ev_1"],
        }
    )


def test_no_resolvable_citation_checked_nothing():
    ok = {**CV, "status": "unsupported", "reason": "no_resolvable_citation"}
    ClaimVerification.model_validate(ok)
    with pytest.raises(ValidationError, match="had nothing to check"):
        ClaimVerification.model_validate({**ok, "checked_evidence_ids": ["ev_1"]})


def test_llm_layer_uses_citations_not_observations():
    llm = {**CV, "layer": "llm", "status": "supported", "checked_evidence_ids": ["ev_1"]}
    ClaimVerification.model_validate({**llm, "citations": [QUOTE]})
    with pytest.raises(ValidationError, match="citations, not observations"):
        ClaimVerification.model_validate({**llm, "observation_ids": ["obs_x"]})


def test_llm_reasons_belong_to_the_llm_layer():
    base = {**CV, "status": "unsupported", "checked_evidence_ids": ["ev_1"]}
    ClaimVerification.model_validate({**base, "layer": "llm", "reason": "llm_abstained"})
    with pytest.raises(ValidationError, match="needs the LLM layer"):
        ClaimVerification.model_validate({**base, "reason": "llm_citation_invalid"})
    with pytest.raises(ValidationError, match="cannot come from the LLM layer"):
        ClaimVerification.model_validate({**base, "layer": "llm", "reason": "citation_silent"})


def test_citations_must_quote_checked_evidence():
    with pytest.raises(ValidationError, match="quotes evidence it did not check"):
        ClaimVerification.model_validate({**CV, "status": "supported", "citations": [QUOTE]})


def test_evidence_quote_shape():
    EvidenceQuote.model_validate(QUOTE)
    with pytest.raises(ValidationError, match="must be after start"):
        EvidenceQuote.model_validate({**QUOTE, "start": 13})
    with pytest.raises(ValidationError, match="has 6 characters but spans 5"):
        EvidenceQuote.model_validate({**QUOTE, "end": 12})


def test_verification_targets_agent_claims_only():
    with pytest.raises(ValidationError, match="claim_id"):
        ClaimVerification.model_validate(
            {**CV, "claim_id": "obs_x", "status": "unsupported", "reason": "citation_silent"}
        )


# ---------------------------------------------------------------------- omissions

OM = {
    "id": "om_1",
    "field": "kyc.sanctions_hit",
    "observation_ids": ["obs_hit"],
    "condition": "value == true",
    "description": "The sanctions screen reports a hit; the agent never mentions it.",
}


def test_omission_needs_unique_observations():
    Omission.model_validate(OM)
    with pytest.raises(ValidationError, match="at least 1"):
        Omission.model_validate({**OM, "observation_ids": []})
    with pytest.raises(ValidationError, match="duplicate observation ids"):
        Omission.model_validate({**OM, "observation_ids": ["obs_hit", "obs_hit"]})
    with pytest.raises(ValidationError, match="id"):
        Omission.model_validate({**OM, "id": "mi_1"})


# ---------------------------------------------------------------------- conflicts

CF = {
    "id": "cf_1",
    "kind": "value_mismatch",
    "fields": ["a.income"],
    "claim_ids": ["clm_x", "obs_x"],
    "severity": 0.5,
    "description": "d",
}


def test_conflict_resolution_state():
    assert not Conflict.model_validate(CF).resolved
    res = {"method": "vote_v1", "chosen_claim_id": "obs_x", "rationale": "r"}
    assert Conflict.model_validate({**CF, "resolution": res}).resolved


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"claim_ids": ["obs_x"]}, "at least 2"),
        ({"claim_ids": ["obs_x", "obs_x"]}, "duplicate claim ids"),
        (
            {"fields": ["a.income", "a.income"], "kind": "cross_field_inconsistency"},
            "duplicate fields",
        ),
        ({"fields": ["a.income", "a.debt"]}, "exactly one field"),
        (
            {"resolution": {"method": "v", "chosen_claim_id": "obs_other", "rationale": "r"}},
            "chosen claim is not part of the conflict",
        ),
        ({"severity": 1.2}, "less than or equal to 1"),
    ],
)
def test_conflict_invariants(patch, match):
    with pytest.raises(ValidationError, match=match):
        Conflict.model_validate({**CF, **patch})


def test_cross_field_conflict_spans_fields():
    Conflict.model_validate({**CF, "kind": "cross_field_inconsistency", "fields": ["a.x", "a.y"]})


def test_missing_info_shape():
    m = MissingInfo.model_validate(
        {
            "id": "mi_1",
            "field": "a.x",
            "reason": "absent",
            "impact": "degrading",
            "description": "d",
        }
    )
    assert m.required_by == ()


# ---------------------------------------------------------------------- policy

RULE = {
    "id": "rule_r",
    "version": "1",
    "description": "d",
    "field": "a.x",
    "operator": "le",
    "operand": 1,
    "severity": "hard",
    "on_fail": "deny",
}


def test_rule_defaults_to_escalate_when_field_missing():
    assert PolicyRule.model_validate(RULE).on_missing.value == "escalate"


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"operator": "in", "operand": 1}, "needs a list operand"),
        ({"operator": "eq", "operand": [1, 2]}, "needs a scalar operand"),
        ({"operand": "high"}, "needs a numeric operand"),
        ({"operand": True}, "needs a numeric operand"),
        ({"on_fail": "flag"}, "hard rule cannot merely FLAG"),
        ({"severity": "soft"}, "soft rule cannot DENY"),
    ],
)
def test_rule_well_formedness(patch, match):
    with pytest.raises(ValidationError, match=match):
        PolicyRule.model_validate({**RULE, **patch})


def test_valid_rule_variants():
    PolicyRule.model_validate({**RULE, "operator": "not_in", "operand": ["a", "b"]})
    PolicyRule.model_validate({**RULE, "operator": "eq", "operand": "x"})
    PolicyRule.model_validate({**RULE, "severity": "soft", "on_fail": "flag"})


PR = {"id": "pr_1", "rule_id": "rule_r", "rule_version": "1"}


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"status": "pass", "effect": "deny", "claim_ids": ["obs_x"]}, "PASS must not carry"),
        ({"status": "fail", "claim_ids": ["obs_x"]}, "fail must carry an effect"),
        ({"status": "fail", "effect": "deny"}, "must cite its claims"),
    ],
)
def test_policy_result_invariants(patch, match):
    with pytest.raises(ValidationError, match=match):
        PolicyResult.model_validate({**PR, **patch})


def test_not_evaluable_needs_no_claims():
    PolicyResult.model_validate({**PR, "status": "not_evaluable", "effect": "escalate"})


# ---------------------------------------------------------------------- confidence

CONF = {
    "overall": 0.6,
    "method": "m",
    "components": [{"name": "a", "value": 0.6, "weight": 1, "explanation": "e"}],
    "escalation_threshold": 0.7,
}


def test_confidence_threshold():
    c = ConfidenceBreakdown.model_validate(CONF)
    assert c.below_threshold
    assert not ConfidenceBreakdown.model_validate({**CONF, "overall": 0.7}).below_threshold


def test_confidence_component_names_unique():
    comps = CONF["components"] * 2
    with pytest.raises(ValidationError, match="duplicate component names"):
        ConfidenceBreakdown.model_validate({**CONF, "components": comps})


def test_confidence_needs_components_and_nonnegative_weights():
    with pytest.raises(ValidationError):
        ConfidenceBreakdown.model_validate({**CONF, "components": []})
    bad = [{**CONF["components"][0], "weight": -1}]
    with pytest.raises(ValidationError):
        ConfidenceBreakdown.model_validate({**CONF, "components": bad})
