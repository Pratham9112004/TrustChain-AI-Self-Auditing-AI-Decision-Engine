"""ClaimVerification, Conflict, MissingInfo, PolicyRule, PolicyResult, confidence."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.contracts import (
    ClaimVerification,
    ConfidenceBreakdown,
    Conflict,
    MissingInfo,
    PolicyResult,
    PolicyRule,
)

# ---------------------------------------------------------------------- verification

CV = {
    "id": "cv_1",
    "claim_id": "clm_x",
    "method": "exact",
    "method_version": "1",
    "explanation": "e",
}


@pytest.mark.parametrize("status", ["supported", "contradicted"])
def test_decisive_verification_needs_observations(status):
    with pytest.raises(ValidationError, match=f"{status} needs observation_ids"):
        ClaimVerification.model_validate({**CV, "status": status})
    ClaimVerification.model_validate({**CV, "status": status, "observation_ids": ["obs_x"]})


def test_ungrounded_verification_checked_nothing():
    ClaimVerification.model_validate({**CV, "status": "ungrounded"})
    with pytest.raises(ValidationError, match="had nothing to check"):
        ClaimVerification.model_validate(
            {**CV, "status": "ungrounded", "checked_evidence_ids": ["ev_1"]}
        )


def test_insufficient_may_have_no_observation():
    ClaimVerification.model_validate(
        {**CV, "status": "insufficient", "checked_evidence_ids": ["ev_1"]}
    )


def test_verification_targets_agent_claims_only():
    with pytest.raises(ValidationError, match="claim_id"):
        ClaimVerification.model_validate({**CV, "claim_id": "obs_x", "status": "insufficient"})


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
