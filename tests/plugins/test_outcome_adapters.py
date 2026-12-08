"""Outcome adapters: reading a payload and judging the proposed decision."""

from __future__ import annotations

import pytest

from core.contracts import Decision, OutcomeReport
from core.feedback import OutcomeAdapterError, OutcomeAdapters, outcome_id
from core.storage import Database
from plugins.outcomes import (
    DecisionOutcomeAdapter,
    RevealedDecisionAdapter,
    default_outcome_adapters,
)
from tests.feedback.builders import WORLD, T, make_env


@pytest.fixture(scope="module")
def trace():
    with Database() as db:
        yield make_env(db).audit(WORLD.case(0)).trace


def report(trace, adapter: str, payload: dict) -> OutcomeReport:
    return OutcomeReport(
        trace_id=trace.trace_id, adapter=adapter, payload=payload, observed_at=T,
        reported_by="tester",
    )  # fmt: skip


def with_decision(trace, decision: str):
    return trace.model_copy(
        update={
            "proposal": trace.proposal.model_copy(update={"proposed_decision": Decision(decision)})
        }
    )


def test_the_outcome_is_linked_to_the_trace(trace):
    a = RevealedDecisionAdapter()
    payload = {"correct_decision": "deny", "revealed_facts": {"x.y": 1}}
    o = a.outcome(report(trace, a.name, payload), trace)
    assert o.id == outcome_id(trace.trace_id, a.name)
    assert (o.trace_id, o.case_id, o.target, o.actual) == (
        trace.trace_id, trace.case_id, "decision.correct", "deny",
    )  # fmt: skip
    assert o.revealed_facts == {"x.y": 1}


@pytest.mark.parametrize(
    ("decision", "revealed", "correct"),
    [("approve", "approve", True), ("approve", "deny", False), ("deny", "deny", True),
     ("deny", "approve", False), (Decision.ESCALATE_TO_HUMAN.value, "deny", None)],
)  # fmt: skip
def test_revealed_decision_judgement(trace, decision, revealed, correct):
    a = RevealedDecisionAdapter()
    o = a.outcome(report(trace, a.name, {"correct_decision": revealed}), trace)
    assert o.target == "decision.correct" and o.actual == revealed
    assert a.judge(with_decision(trace, decision), o) is correct


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"correct_decision": "maybe"},
        {"correct_decision": "deny", "extra": 1},
        {"correct_decision": 1},
        {"correct_decision": "escalate_to_human"},
    ],
)
def test_bad_payloads_are_refused(trace, payload):
    a = RevealedDecisionAdapter()
    with pytest.raises(OutcomeAdapterError, match="bad payload"):
        a.outcome(report(trace, a.name, payload), trace)


def test_a_bad_revealed_field_path_is_refused(trace):
    a = RevealedDecisionAdapter()
    payload = {"correct_decision": "deny", "revealed_facts": {"Bad Key": 1}}
    with pytest.raises(OutcomeAdapterError):
        a.outcome(report(trace, a.name, payload), trace)


def test_registry_lookup():
    reg = default_outcome_adapters()
    assert reg.names == ("decision_outcome", "revealed_decision")
    assert isinstance(reg.get("decision_outcome"), DecisionOutcomeAdapter)
    assert isinstance(reg.get("revealed_decision"), RevealedDecisionAdapter)
    with pytest.raises(OutcomeAdapterError, match="unknown outcome adapter 'nope'"):
        reg.get("nope")
    with pytest.raises(ValueError, match="twice"):
        OutcomeAdapters([RevealedDecisionAdapter(), RevealedDecisionAdapter()])


# ---------------------------------------------------------------- decision outcomes


@pytest.mark.parametrize(
    ("status", "actual"),
    [("held_up", "approve"), ("reverted", "deny"), ("failed", "deny"), ("overruled", "deny")],
)
def test_a_decision_outcome_says_whether_going_ahead_was_right(trace, status, actual):
    a = DecisionOutcomeAdapter()
    payload = {"status": status, "revealed_facts": {"python.requires": ">=3.12"}}
    o = a.outcome(report(trace, a.name, payload), trace)
    assert (o.target, o.actual) == ("decision.went_ahead_rightly", actual)
    assert o.revealed_facts == {"python.requires": ">=3.12"}
    assert a.judge(with_decision(trace, "approve"), o) is (actual == "approve")
    assert a.judge(with_decision(trace, "deny"), o) is (actual == "deny")
    assert a.judge(with_decision(trace, Decision.ESCALATE_TO_HUMAN.value), o) is None


@pytest.mark.parametrize(
    "payload",
    [{}, {"status": "other"}, {"status": "held_up", "extra": 1}, {"status": "approve"}],
)
def test_a_decision_outcome_needs_a_known_status(trace, payload):
    a = DecisionOutcomeAdapter()
    with pytest.raises(OutcomeAdapterError, match="bad payload"):
        a.outcome(report(trace, a.name, payload), trace)
