"""Outcome, ErrorAttribution and cross-record validation (ADR-009)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from core.contracts import (
    ErrorAttribution,
    Outcome,
    Party,
    validate_feedback,
)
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
    assert a.regret == 0.0  # the escalation caught the wrong approval
    assert a.primary is not None and a.primary.value == "bad_evidence"


def test_cause_weights_sum_to_one(attribution):
    attribution["causes"][0]["weight"] = 0.4
    with pytest.raises(ValidationError, match="must sum to 1"):
        ErrorAttribution.model_validate(attribution)


def test_causes_must_be_what_the_game_gives(attribution):
    attribution["causes"][0]["weight"], attribution["causes"][1]["weight"] = 0.6, 0.4
    with pytest.raises(ValidationError, match="not what the recorded game gives"):
        ErrorAttribution.model_validate(attribution)


def test_wrong_decisions_need_causes(attribution):
    attribution["causes"] = []
    attribution["primary"] = None
    with pytest.raises(ValidationError, match="needs at least one cause"):
        ErrorAttribution.model_validate(attribution)
    attribution.update(
        proposal_correctness="correct_approve",
        verdict_correctness="correct_approve",
        proposal_game=None,
        proposal_method=None,
    )
    ErrorAttribution.model_validate(attribution)  # nothing wrong, nothing to blame
    attribution["verdict_correctness"] = "escalated"  # a needless escalation costs regret
    with pytest.raises(ValidationError, match=r"correctness gives 0.1"):
        ErrorAttribution.model_validate(attribution)


@pytest.mark.parametrize(
    ("target", "patch", "match"),
    [
        ("outcome", {"trace_id": "trc_other"}, "outcome.trace_id"),
        ("outcome", {"case_id": "APP-OTHER"}, "outcome.case_id"),
        ("outcome", {"target": "service.retired"}, "outcome.target"),
        ("attribution", {"trace_id": "trc_other"}, "attribution.trace_id"),
        ("attribution", {"outcome_id": "out_other"}, "attribution.outcome_id"),
        ("attribution", {"proposal_correctness": "false_deny"}, "proposal correctness"),
        ("attribution", {"verdict_correctness": "blocked"}, "verdict correctness"),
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
    for player in attribution["proposal_game"]["players"]:
        if player["id"] == attribution["causes"][0]["player"]:
            player["node_id"] = "src_not_in_trace"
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
