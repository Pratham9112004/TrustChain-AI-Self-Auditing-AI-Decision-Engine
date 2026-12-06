"""Outcome, ErrorAttribution and cross-record validation (ADR-009)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from core.contracts import (
    AttributedCause,
    ErrorAttribution,
    ErrorCategory,
    Outcome,
    Party,
    validate_feedback,
)
from core.contracts.feedback import CATEGORY_RULES
from tests.contracts.builders import load_example


@pytest.fixture
def outcome() -> dict[str, Any]:
    return load_example("outcome")


@pytest.fixture
def attribution() -> dict[str, Any]:
    return load_example("error_attribution")


def test_examples_validate_together(example_trace, outcome, attribution):
    o = Outcome.model_validate(outcome)
    a = ErrorAttribution.model_validate(attribution)
    validate_feedback(example_trace, o, a)
    validate_feedback(example_trace, o)
    assert {c.party for c in a.causes} == {Party.SOURCE, Party.AGENT}


def test_every_category_has_a_party_and_node_rule():
    assert set(CATEGORY_RULES) == set(ErrorCategory)


@pytest.mark.parametrize(
    ("node_id", "category", "ok"),
    [
        ("src_x", "source_unreliable", True),
        ("clm_x", "source_unreliable", False),
        ("clm_x", "agent_misreported_evidence", True),
        ("obs_x", "agent_misreported_evidence", False),
        ("cv_x", "verification_error", True),
        ("rule_x", "policy_gap", True),
        ("vd_x", "confidence_miscalibrated", True),
        (None, "unattributed", True),
        ("prop_x", "unattributed", False),
        (None, "risk_model_error", False),
    ],
)
def test_causes_must_blame_the_right_kind_of_node(node_id, category, ok):
    data = {"node_id": node_id, "category": category, "weight": 1.0, "explanation": "e"}
    if ok:
        AttributedCause.model_validate(data)
    else:
        with pytest.raises(ValidationError):
            AttributedCause.model_validate(data)


def test_cause_weights_sum_to_one(attribution):
    attribution["causes"][0]["weight"] = 0.9
    with pytest.raises(ValidationError, match="must sum to 1"):
        ErrorAttribution.model_validate(attribution)


def test_wrong_decisions_need_causes(attribution):
    attribution["causes"] = []
    with pytest.raises(ValidationError, match="needs at least one cause"):
        ErrorAttribution.model_validate(attribution)
    attribution["proposal_correctness"] = "correct_approve"
    ErrorAttribution.model_validate(attribution)  # nothing wrong, nothing to blame


@pytest.mark.parametrize(
    ("target", "patch", "match"),
    [
        ("outcome", {"trace_id": "trc_other"}, "outcome.trace_id"),
        ("outcome", {"case_id": "APP-OTHER"}, "outcome.case_id"),
        ("outcome", {"target": "loan.prepaid"}, "outcome.target"),
        ("attribution", {"trace_id": "trc_other"}, "attribution.trace_id"),
        ("attribution", {"outcome_id": "out_other"}, "attribution.outcome_id"),
        ("attribution", {"proposal_correctness": "correct_deny"}, "proposal correctness"),
        ("attribution", {"verdict_correctness": "false_approve"}, "verdict correctness"),
    ],
)
def test_cross_record_mismatches(example_trace, outcome, attribution, target, patch, match):
    {"outcome": outcome, "attribution": attribution}[target].update(patch)
    with pytest.raises(ValueError, match=match):
        validate_feedback(
            example_trace,
            Outcome.model_validate(outcome),
            ErrorAttribution.model_validate(attribution),
        )


def test_attribution_must_blame_nodes_of_the_trace(example_trace, outcome, attribution):
    attribution["causes"][0]["node_id"] = "src_not_in_trace"
    with pytest.raises(ValueError, match="src_not_in_trace, which is not in the trace"):
        validate_feedback(
            example_trace,
            Outcome.model_validate(outcome),
            ErrorAttribution.model_validate(attribution),
        )


def test_outcome_without_prediction_skips_target_check(minimal, outcome):
    from tests.contracts.builders import build

    trace = build(minimal)
    outcome.update(trace_id=trace.trace_id, case_id=trace.case_id, target="anything.else")
    validate_feedback(trace, Outcome.model_validate(outcome))


@pytest.mark.parametrize(
    ("code", "proposed", "fits"),
    [
        ("block", "approve", {"blocked"}),
        ("escalate_to_human", "approve", {"escalated"}),
        ("allow", "approve", {"correct_approve", "false_approve"}),
        ("allow_with_warnings", "deny", {"correct_deny", "false_deny"}),
        ("allow", "escalate_to_human", {"escalated"}),
    ],
)
def test_which_correctness_fits_which_verdict(code, proposed, fits):
    """A BLOCK is judged as BLOCKED, an escalation as ESCALATED, and an allowed action as
    the decision it let run."""
    from core.contracts import Verdict
    from core.contracts.feedback import DecisionCorrectness, verdict_correctness_fits
    from tests.contracts.test_verdict import verdict

    blockers = {
        "block": [{"code": "policy_deny", "subject": "pr_1"}],
        "escalate_to_human": [{"code": "unresolved_conflict", "subject": "cf_1"}],
    }.get(code, [])
    warnings = (
        [{"code": "claim_unsupported", "subject": "cv_1"}] if code == "allow_with_warnings" else []
    )
    v = Verdict.model_validate(
        verdict(code=code, proposed_decision=proposed, blockers=blockers, warnings=warnings)
    )
    assert {c.value for c in DecisionCorrectness if verdict_correctness_fits(c, v)} == fits
