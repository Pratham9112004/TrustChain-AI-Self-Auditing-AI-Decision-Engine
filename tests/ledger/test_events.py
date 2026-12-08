"""Audit events (ADR-057): append-only, ordered per audit, and covered by the hash-chained
log, including the lookup columns that decide an audit's status."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import update
from sqlalchemy.exc import DatabaseError, IntegrityError

from core.contracts import (
    AuditEvent,
    EventBody,
    HumanChoice,
    HumanDecision,
    OutcomeNote,
    Superseded,
    VisibilityChange,
)
from core.graph import GraphRepository
from core.ledger import EventStore
from core.ledger import verify_log as verify
from core.storage import Database
from core.storage import schema as t
from tests.graph.builders import contradicted_trace, example_trace
from tests.ledger.test_log import tamper

T0 = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


def clock():
    ticks = itertools.count()
    return lambda: T0 + timedelta(seconds=next(ticks))


@pytest.fixture
def db():
    with Database() as database:
        yield database


@pytest.fixture
def traces(db):
    repo = GraphRepository(db, clock=clock())
    a, b = example_trace(), contradicted_trace()
    repo.save(a)
    repo.save(b)
    return a.trace_id, b.trace_id


@pytest.fixture
def store(db):
    return EventStore(db, clock=clock())


APPROVE = HumanDecision(choice="approve", channel="cli", actor="dev", note="fine")


def test_events_are_numbered_per_audit_and_read_back_in_order(store, traces):
    a, b = traces
    e1 = store.append(a, VisibilityChange(visibility="private", actor="auditor", reasons=("x",)))
    e2 = store.append(b, Superseded(by_trace_id=a))
    e3 = store.append(a, APPROVE)
    e4 = store.append(a, OutcomeNote(status="held_up", reported_by="agent"))
    assert [e.seq for e in (e1, e2, e3, e4)] == [1, 1, 2, 3]
    assert e1.id.startswith("evt_") and len({e1.id, e2.id, e3.id, e4.id}) == 4
    assert store.of(a) == (e1, e3, e4)
    assert store.all() == {a: (e1, e3, e4), b: (e2,)}
    assert store.of("trc_unknown") == ()


def test_an_event_needs_a_stored_audit(store):
    with pytest.raises(IntegrityError):
        store.append("trc_missing", APPROVE)


def test_every_event_is_logged_and_verifies(db, store, traces):
    a, _ = traces
    store.append(a, APPROVE)
    store.append(a, OutcomeNote(status="reverted", reported_by="user", note="broke CI"))
    report = verify(db)
    assert report.ok, report.errors
    assert report.entries == 4  # two traces, two events
    assert [e.kind for e in store.log.entries()][-2:] == ["event", "event"]


def test_events_are_append_only(db, store, traces):
    store.append(traces[0], APPROVE)
    with pytest.raises(DatabaseError), db.engine.begin() as conn:
        conn.execute(update(t.audit_events).values(kind="superseded"))


def test_a_rewritten_event_fails_verification(db, store, traces):
    ev = store.append(traces[0], APPROVE)
    forged = ev.model_copy(
        update={"body": APPROVE.model_copy(update={"choice": HumanChoice.REJECT})}
    )
    tamper(
        db,
        update(t.audit_events)
        .where(t.audit_events.c.id == ev.id)
        .values(json=forged.model_dump_json()),
    )
    report = verify(db)
    assert not report.ok
    assert any("was changed after it was logged" in e for e in report.errors)


@pytest.mark.parametrize(
    "column, value",
    [("kind", "superseded"), ("seq", 7), ("trace_id", "other")],
)
def test_lookup_columns_must_agree_with_the_logged_event(db, store, traces, column, value):
    """Status is folded over these columns, so editing one without the JSON is caught."""
    ev = store.append(traces[0], APPROVE)
    if column == "trace_id":
        value = traces[1]
    tamper(db, update(t.audit_events).where(t.audit_events.c.id == ev.id).values(**{column: value}))
    report = verify(db)
    assert f"event {ev.id}: lookup columns disagree with the stored record" in report.errors


def test_event_bodies_are_a_closed_union():
    adapter = TypeAdapter(EventBody)
    assert isinstance(adapter.validate_python({"kind": "superseded", "by_trace_id": "trc_x"}),
                      Superseded)  # fmt: skip
    with pytest.raises(ValidationError):
        adapter.validate_python({"kind": "deleted"})
    with pytest.raises(ValidationError):
        HumanDecision(choice="maybe", channel="cli", actor="dev")
    with pytest.raises(ValidationError):
        AuditEvent(id="evt_x", trace_id="trc_x", seq=0, at=T0, body=APPROVE)
