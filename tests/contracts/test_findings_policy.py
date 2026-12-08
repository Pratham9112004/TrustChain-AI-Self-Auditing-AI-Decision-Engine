"""ClaimVerification, Conflict (and its sides), MissingInfo, policy rule kinds, PolicyResult,
confidence."""

from __future__ import annotations

import math

import pytest
from pydantic import TypeAdapter, ValidationError

from core.contracts import (
    ClaimVerification,
    ConfidenceBreakdown,
    Conflict,
    ConflictSide,
    EvidenceQuote,
    ForbiddenRule,
    HumanApprovalRule,
    MissingInfo,
    Omission,
    PolicyResult,
    PolicyRule,
    RequiredEvidenceRule,
    RuleEffect,
    SourceRequirementRule,
    ThresholdRule,
)
from core.contracts.findings import resolves
from core.contracts.policy import EFFECT_WEIGHT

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


def side(ids, weight, share, value=1):
    return {"claim_ids": ids, "value": value, "weight": weight, "share": share}


def weighed(w_top: float, w_other: float, margin: float = 0.5, chosen: str | None = "obs_a"):
    """A two-sided conflict with consistent softmax shares."""
    e_top, e_other = math.exp(w_top), math.exp(w_other)
    s_top, s_other = e_top / (e_top + e_other), e_other / (e_top + e_other)
    data = {
        **CF,
        "claim_ids": ["obs_a", "clm_a", "obs_b"],
        "sides": [side(["obs_a", "clm_a"], w_top, s_top), side(["obs_b"], w_other, s_other, 2)],
        "min_margin": margin,
    }
    if chosen is not None:
        data["resolution"] = {"method": "v", "chosen_claim_id": chosen, "rationale": "r"}
    return data


def test_weighed_conflict_resolved_by_a_clear_margin():
    cf = Conflict.model_validate(weighed(math.log(19), math.log(4 / 1)))  # 0.83 vs 0.17
    assert cf.resolved
    assert cf.side_of("clm_a") is cf.sides[0]
    assert cf.rejected_claim_ids == ("obs_b",)


def test_weighed_conflict_without_a_clear_margin_must_stay_unresolved():
    data = weighed(math.log(9), math.log(4))  # 0.69 vs 0.31: margin 0.38 < 0.5
    with pytest.raises(ValidationError, match="must be unresolved"):
        Conflict.model_validate(data)
    cf = Conflict.model_validate(weighed(math.log(9), math.log(4), chosen=None))
    assert not cf.resolved
    assert cf.rejected_claim_ids == ()


def test_clear_margin_must_be_resolved():
    with pytest.raises(ValidationError, match="must be resolved"):
        Conflict.model_validate(weighed(math.log(19), 0.0, chosen=None))


def test_a_tie_never_resolves_even_with_a_zero_margin():
    assert not resolves(0.0, 0.0)
    assert resolves(0.1, 0.0)
    with pytest.raises(ValidationError, match="must be unresolved"):
        Conflict.model_validate(weighed(1.0, 1.0, margin=0.0))


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"min_margin": None}, "at least 2 sides and a min_margin"),
        ({"kind": "cross_field_inconsistency", "fields": ["a.x", "a.y"]}, "only a value mismatch"),
        ({"claim_ids": ["obs_a", "clm_a", "obs_c"]}, "must split claim_ids"),
        (
            {"resolution": {"method": "v", "chosen_claim_id": "obs_b", "rationale": "r"}},
            "strongest side",
        ),
    ],
)
def test_weighed_conflict_invariants(patch, match):
    with pytest.raises(ValidationError, match=match):
        Conflict.model_validate({**weighed(math.log(19), math.log(4)), **patch})


def test_side_shares_must_be_the_softmax_of_the_weights():
    data = weighed(math.log(19), math.log(4))
    data["sides"][0] = {**data["sides"][0], "share": 0.9}
    with pytest.raises(ValidationError, match="not the softmax"):
        Conflict.model_validate(data)


def test_sides_are_listed_strongest_first():
    data = weighed(math.log(4), math.log(19), chosen=None)
    data["resolution"] = {"method": "v", "chosen_claim_id": "obs_b", "rationale": "r"}
    with pytest.raises(ValidationError, match="strongest first"):
        Conflict.model_validate(data)


def test_side_weight_must_be_finite():
    with pytest.raises(ValidationError, match="finite"):
        ConflictSide.model_validate(side(["obs_a"], math.inf, 1.0))


MI = {"id": "mi_1", "field": "a.x", "reason": "absent", "impact": "degrading", "description": "d"}


def test_missing_info_shape():
    m = MissingInfo.model_validate(MI)
    assert (m.required_by, m.rank, m.would_clear, m.unblocks) == ((), 1, (), False)


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"rank": 0}, "greater than or equal to 1"),
        ({"required_by": ["rule_a", "rule_a"]}, "required_by lists an item twice"),
        ({"would_clear": ["pr_1", "pr_1"]}, "would_clear lists an item twice"),
        (
            {"suggested_sources": ["requirements_doc", "requirements_doc"]},
            "suggested_sources lists",
        ),
        ({"unblocks": True}, "would clear nothing"),
        ({"reason": "guessed"}, "reason"),
    ],
)
def test_missing_info_invariants(patch, match):
    with pytest.raises(ValidationError, match=match):
        MissingInfo.model_validate({**MI, **patch})


@pytest.mark.parametrize("reason", ["absent", "unverified", "disputed", "uncorroborated"])
def test_missing_reasons(reason):
    assert MissingInfo.model_validate({**MI, "reason": reason}).reason.value == reason


# ---------------------------------------------------------------------- policy

RULES = TypeAdapter(PolicyRule)

RULE = {
    "id": "rule_r",
    "kind": "threshold",
    "version": "1",
    "description": "d",
    "field": "a.x",
    "operator": "le",
    "operand": 1,
    "severity": "hard",
    "on_fail": "deny",
}


def test_rule_defaults_to_escalate_when_field_missing():
    assert RULES.validate_python(RULE).on_missing.value == "escalate"


def test_rule_kind_is_required_and_selects_the_model():
    with pytest.raises(ValidationError, match="Unable to extract tag"):
        RULES.validate_python({k: v for k, v in RULE.items() if k != "kind"})
    with pytest.raises(ValidationError, match="does not match any of the expected tags"):
        RULES.validate_python({**RULE, "kind": "lambda"})
    assert isinstance(RULES.validate_python(RULE), ThresholdRule)
    assert ThresholdRule.model_validate(RULE).reads == ("a.x",)


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"operator": "in", "operand": 1}, "needs a list operand"),
        ({"operator": "eq", "operand": [1, 2]}, "needs a scalar operand"),
        ({"operand": "high"}, "needs a numeric operand"),
        ({"operand": True}, "needs a numeric operand"),
        ({"on_fail": "flag"}, "hard rule cannot merely FLAG"),
        ({"severity": "soft"}, "soft rule cannot DENY"),
        ({"operator": "eq", "operand": "x", "unit": "EUR"}, "unit only applies to numeric"),
        ({"script": "x < 1"}, "Extra inputs"),
    ],
)
def test_rule_well_formedness(patch, match):
    with pytest.raises(ValidationError, match=match):
        RULES.validate_python({**RULE, **patch})


def test_valid_rule_variants():
    RULES.validate_python({**RULE, "operator": "not_in", "operand": ["a", "b"]})
    RULES.validate_python({**RULE, "operator": "eq", "operand": "x"})
    RULES.validate_python({**RULE, "severity": "soft", "on_fail": "flag"})
    RULES.validate_python({**RULE, "unit": "EUR"})


BASE = {"version": "1", "description": "d", "severity": "hard", "on_fail": "escalate"}


def test_required_evidence_rule():
    r = RULES.validate_python({**BASE, "id": "rule_e", "kind": "required_evidence", "field": "a.x"})
    assert isinstance(r, RequiredEvidenceRule)
    assert r.reads == ("a.x",)


def test_forbidden_rule():
    r = RULES.validate_python(
        {**BASE, "id": "rule_f", "kind": "forbidden", "tools": ["pay.run"], "decisions": ["deny"]}
    )
    assert isinstance(r, ForbiddenRule)
    assert r.reads == ()
    with pytest.raises(ValidationError, match="forbids nothing"):
        RULES.validate_python({**BASE, "id": "rule_f", "kind": "forbidden"})
    with pytest.raises(ValidationError, match="tools lists an item twice"):
        RULES.validate_python({**BASE, "id": "rule_f", "kind": "forbidden", "tools": ["a", "a"]})
    with pytest.raises(ValidationError, match="decisions"):
        RULES.validate_python({**BASE, "id": "rule_f", "kind": "forbidden", "decisions": ["pay"]})


def test_human_approval_rule_only_escalates():
    data = {**BASE, "id": "rule_h", "kind": "human_approval", "field": "a.x", "above": 1000}
    r = RULES.validate_python(data)
    assert isinstance(r, HumanApprovalRule)
    with pytest.raises(ValidationError, match="fails with ESCALATE"):
        RULES.validate_python({**data, "on_fail": "deny"})


def test_source_requirement_rule():
    data = {**BASE, "id": "rule_s", "kind": "source_requirement", "field": "a.x"}
    assert isinstance(
        RULES.validate_python({**data, "source_types": ["requirements_doc"]}), SourceRequirementRule
    )
    assert RULES.validate_python({**data, "min_sources": 2}).min_sources == 2
    with pytest.raises(ValidationError, match="otherwise this is a required_evidence rule"):
        RULES.validate_python(data)
    with pytest.raises(ValidationError, match="source_types lists a type twice"):
        RULES.validate_python({**data, "source_types": ["a", "a"]})
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        RULES.validate_python({**data, "min_sources": 0, "source_types": ["a"]})


PR = {"id": "pr_1", "rule_id": "rule_r", "rule_version": "1"}


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"status": "pass", "effect": "deny", "claim_ids": ["obs_x"]}, "PASS must not carry"),
        ({"status": "fail", "claim_ids": ["obs_x"]}, "fail must carry an effect"),
        (
            {"status": "pass", "claim_ids": ["obs_x", "obs_x"]},
            "claim_ids lists an id twice",
        ),
        ({"status": "pass", "evidence_ids": ["ev_1", "ev_1"]}, "evidence_ids lists an id twice"),
        ({"status": "pass", "subject_ids": ["tc_1", "tc_1"]}, "subject_ids lists an id twice"),
        ({"status": "pass", "subject_ids": ["trc_x"]}, "subject_ids"),
    ],
)
def test_policy_result_invariants(patch, match):
    with pytest.raises(ValidationError, match=match):
        PolicyResult.model_validate({**PR, **patch})


def test_not_evaluable_needs_no_claims():
    PolicyResult.model_validate({**PR, "status": "not_evaluable", "effect": "escalate"})


def test_effect_weights_rank_deny_above_escalate_above_flag():
    assert EFFECT_WEIGHT[RuleEffect.DENY] > EFFECT_WEIGHT[RuleEffect.ESCALATE]
    assert EFFECT_WEIGHT[RuleEffect.ESCALATE] > EFFECT_WEIGHT[RuleEffect.FLAG] > EFFECT_WEIGHT[None]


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
