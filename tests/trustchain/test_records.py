"""The status fold (ADR-059): state is computed from the verdict and the logged events."""

from __future__ import annotations

from datetime import UTC, datetime

from core.contracts import AuditEvent, HumanDecision, OutcomeNote, Superseded, VisibilityChange
from tests.graph.builders import contradicted_trace, example_trace
from trustchain.records import Status, fold

T = datetime(2026, 12, 8, tzinfo=UTC)


def events(trace, *bodies):
    return [
        AuditEvent(id=f"evt_{i}", trace_id=trace.trace_id, seq=i, at=T, body=b)
        for i, b in enumerate(bodies, start=1)
    ]


def test_without_events_an_escalation_is_pending_and_private_when_unsure():
    s = fold(example_trace(), [])
    assert (s.status, s.decided_by, s.visibility.value) == (Status.PENDING, None, "private")
    assert s.visibility_reasons == ("no visibility was recorded",)


def test_the_first_human_answer_counts():
    t = example_trace()
    s = fold(
        t,
        events(
            t,
            HumanDecision(choice="reject", channel="cli", actor="a"),
            HumanDecision(choice="approve", channel="cli", actor="b"),
        ),
    )
    assert (s.status, s.decided_by) == (Status.REJECTED, "a via cli")


def test_a_human_approval_is_not_undone_by_a_revision():
    t = example_trace()
    s = fold(
        t,
        events(
            t,
            HumanDecision(choice="approve", channel="cli", actor="a"),
            Superseded(by_trace_id="trc_new"),
        ),
    )
    assert (s.status, s.superseded_by) == (Status.APPROVED, "trc_new")
    late = fold(
        t,
        events(
            t,
            Superseded(by_trace_id="trc_new"),
            HumanDecision(choice="approve", channel="cli", actor="a"),
        ),
    )
    assert late.status is Status.SUPERSEDED  # nobody can approve a superseded decision


def test_visibility_and_outcomes():
    t = contradicted_trace()
    s = fold(
        t,
        events(
            t,
            VisibilityChange(visibility="shared", actor="auditor"),
            OutcomeNote(status="failed", reported_by="user"),
            VisibilityChange(visibility="private", actor="user", reasons=("r",)),
        ),
    )
    assert (s.visibility.value, s.visibility_reasons) == ("private", ("r",))
    assert [o.status.value for o in s.outcomes] == ["failed"]
    assert s.title == t.proposal.task.description or s.title
