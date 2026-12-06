"""The hash-chained audit log (ADR-035): every stored trace and outcome is logged, and any
later change to the records or the chain fails ``verify_log``.

The tamper tests act as an attacker with write access to the database file: they drop
the append-only triggers first, then edit rows directly.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import DatabaseError

from core.contracts import canonical_json
from core.graph import GraphRepository
from core.ledger import GENESIS, AuditLog, EntryKind, entry_hash, payload_hash, read_entries
from core.ledger import verify_log as verify
from core.storage import Database
from core.storage import schema as t
from tests.graph.builders import contradicted_trace, example_outcome, example_trace, live_audit

T = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


@pytest.fixture
def db():
    with Database() as database:
        yield database


@pytest.fixture
def repo(db):
    """Three traces and one outcome: log entries 1..4 (trace, trace, outcome, trace)."""
    r = GraphRepository(db, clock=lambda: T)
    r.save(example_trace())
    r.save(live_audit()[0])
    r.add_outcome(example_outcome())
    r.save(contradicted_trace())
    return r


def attacker(db):
    """A write connection with the append-only triggers removed."""
    conn = db.engine.begin()
    c = conn.__enter__()
    for table in t.APPEND_ONLY:
        for op in ("update", "delete"):
            c.exec_driver_sql(f"DROP TRIGGER IF EXISTS {table.name}_no_{op}")
    return conn, c


def tamper(db, *statements):
    conn, c = attacker(db)
    try:
        for s in statements:
            c.execute(s)
    finally:
        conn.__exit__(None, None, None)


def rechain(db, from_seq: int = 1):
    """Recompute payload and entry hashes from ``from_seq`` on: a full chain rewrite."""
    entries = read_entries(db)
    with db.engine.connect() as conn:
        stored = {
            "trace": dict(conn.execute(select(t.traces.c.trace_id, t.traces.c.json)).all()),
            "outcome": dict(conn.execute(select(t.outcomes.c.id, t.outcomes.c.json)).all()),
        }
    prev = GENESIS if from_seq == 1 else entries[from_seq - 2].entry_hash
    statements = []
    for e in entries[from_seq - 1 :]:
        text = stored.get(e.kind, {}).get(e.ref_id)
        p = e.payload_hash if text is None else payload_hash(text)
        h = entry_hash(e.seq, e.kind, e.ref_id, p, prev, e.recorded_at)
        statements.append(
            update(t.audit_log)
            .where(t.audit_log.c.seq == e.seq)
            .values(payload_hash=p, prev_hash=prev, entry_hash=h)
        )
        prev = h
    tamper(db, *statements)
    return prev


def trace_id_at(db, seq: int) -> str:
    return next(e.ref_id for e in read_entries(db) if e.seq == seq)


def forge_trace(db, seq: int):
    tid = trace_id_at(db, seq)
    with db.engine.connect() as conn:
        text = conn.execute(select(t.traces.c.json).where(t.traces.c.trace_id == tid)).scalar()
    tamper(
        db,
        update(t.traces)
        .where(t.traces.c.trace_id == tid)
        .values(json=text.replace('"approve"', '"deny"', 1)),
    )


# ---------------------------------------------------------------- the chain


def test_an_empty_log_verifies():
    with Database() as db:
        report = verify(db)
        assert report.ok and report.entries == 0 and report.head == GENESIS
        assert verify(db, expect_head=GENESIS).ok


def test_every_trace_and_outcome_is_logged_in_order(repo, db):
    entries = read_entries(db)
    assert [e.seq for e in entries] == [1, 2, 3, 4]
    assert [e.kind for e in entries] == ["trace", "trace", "outcome", "trace"]
    assert entries[0].prev_hash == GENESIS
    for a, b in itertools.pairwise(entries):
        assert b.prev_hash == a.entry_hash
    assert all(e.entry_hash == e.expected_hash() for e in entries)
    assert all(e.recorded_at == T.isoformat() for e in entries)
    assert len(repo.log) == 4 and repo.log.head() == entries[-1].entry_hash
    report = verify(db)
    assert report.ok and report.entries == 4 and report.head == repo.log.head()
    assert "audit log OK: 4 entries" in report.render()


def test_the_payload_hash_is_over_the_exact_stored_bytes(repo, db):
    first = read_entries(db)[0]
    with db.engine.connect() as conn:
        text = conn.execute(
            select(t.traces.c.json).where(t.traces.c.trace_id == first.ref_id)
        ).scalar()
    assert first.payload_hash == payload_hash(text)


def test_saving_the_same_audit_again_logs_nothing(repo, db):
    repo.save(example_trace())
    repo.add_outcome(example_outcome())
    assert len(repo.log) == 4 and verify(db).ok


def test_the_anchor_is_found_wherever_it_is_in_the_chain(repo, db):
    entries = read_entries(db)
    assert verify(db, expect_head=entries[-1].entry_hash).anchor_seq == 4
    report = verify(db, expect_head=entries[1].entry_hash)
    assert report.ok and report.anchor_seq == 2  # the log grew since: still fine
    assert "anchor found at seq 2" in report.render()


def test_a_new_entry_after_a_logged_head_is_appended_to_it(repo, db):
    head = repo.log.head()
    with db.engine.begin() as conn:
        e = AuditLog(db, lambda: T).append(conn, EntryKind.TRACE, "trc_x", "{}")
    assert e.seq == 5 and e.prev_hash == head


# ---------------------------------------------------------------- the triggers


# The feedback and learning-ledger tables are covered with populated rows in tests/feedback.
@pytest.mark.parametrize("table", (t.audit_log, t.traces, t.outcomes), ids=lambda x: x.name)
def test_triggers_refuse_update_and_delete(repo, db, table):
    with pytest.raises(DatabaseError, match="append-only"), db.engine.begin() as conn:
        conn.execute(
            update(table).values(json="{}") if "json" in table.c else update(table).values(kind="x")
        )
    with pytest.raises(DatabaseError, match="append-only"), db.engine.begin() as conn:
        conn.execute(delete(table))
    assert verify(db).ok


# ---------------------------------------------------------------- tampering


def failed(db, match: str, *, seq: int | None = None, **kw):
    report = verify(db, **kw)
    assert not report.ok
    assert any(match in e for e in report.errors), report.errors
    if seq is not None:
        assert report.first_bad_seq == seq
    assert "audit log FAILED" in report.render()
    return report


def test_an_edited_trace_fails_at_its_entry(repo, db):
    forge_trace(db, 2)
    r = failed(db, "was changed after it was logged", seq=2)
    assert "first bad entry: seq 2" in r.render()


def test_an_edited_outcome_fails_at_its_entry(repo, db):
    tamper(db, update(t.outcomes).values(json=canonical_json({"forged": True})))
    failed(db, "stored outcome", seq=3)


def test_covering_an_edit_by_rehashing_the_entry_breaks_its_entry_hash(repo, db):
    forge_trace(db, 2)
    tid = trace_id_at(db, 2)
    with db.engine.connect() as conn:
        text = conn.execute(select(t.traces.c.json).where(t.traces.c.trace_id == tid)).scalar()
    tamper(
        db,
        update(t.audit_log).where(t.audit_log.c.seq == 2).values(payload_hash=payload_hash(text)),
    )
    failed(db, "seq 2: entry_hash does not match", seq=2)


def test_recomputing_an_edited_entry_breaks_the_next_link(repo, db):
    """Back-dating entry 2 and recomputing its own hash leaves it self-consistent; entry 3
    still links to the old hash."""
    e = read_entries(db)[1]
    when = "2020-01-01T00:00:00+00:00"
    new = entry_hash(e.seq, e.kind, e.ref_id, e.payload_hash, e.prev_hash, when)
    tamper(
        db,
        update(t.audit_log).where(t.audit_log.c.seq == 2).values(recorded_at=when, entry_hash=new),
    )
    r = failed(db, "seq 3: prev_hash does not link", seq=3)
    assert not any(x.startswith("seq 2") for x in r.errors)


def test_a_full_rewrite_is_caught_by_the_anchor_or_the_contract(repo, db):
    """Rewriting every hash from the edit on gives a self-consistent chain. The forged
    trace still fails its own contract, and the old head is gone from the chain."""
    old_head = repo.log.head()
    forge_trace(db, 2)
    rechain(db, 2)
    failed(db, "stored trace", seq=2)  # 'approve' -> 'deny' breaks the verdict's own checks
    failed(db, "is not in the chain", expect_head=old_head)


def test_a_deleted_middle_entry_is_detected(repo, db):
    tamper(db, delete(t.audit_log).where(t.audit_log.c.seq == 2))
    r = failed(db, "expected seq 2", seq=3)
    assert any("prev_hash does not link" in e for e in r.errors)
    assert any("is stored but was never logged" in e for e in r.errors)


def test_reordered_entries_are_detected(repo, db):
    tamper(
        db,
        update(t.audit_log).where(t.audit_log.c.seq == 2).values(seq=-2),
        update(t.audit_log).where(t.audit_log.c.seq == 1).values(seq=2),
        update(t.audit_log).where(t.audit_log.c.seq == -2).values(seq=1),
    )
    failed(db, "entry_hash does not match", seq=1)


def test_truncation_is_caught_only_with_an_anchor(repo, db):
    """Removing the newest entry and its record leaves a valid shorter chain (a known
    limit, ADR-035): only a head kept elsewhere reveals it."""
    old_head = repo.log.head()
    last = read_entries(db)[-1]
    tamper(
        db,
        delete(t.audit_log).where(t.audit_log.c.seq == last.seq),
        delete(t.graph_edges).where(t.graph_edges.c.trace_id == last.ref_id),
        delete(t.graph_nodes).where(t.graph_nodes.c.trace_id == last.ref_id),
        delete(t.traces).where(t.traces.c.trace_id == last.ref_id),
    )
    assert verify(db).ok
    failed(db, "is not in the chain (truncated or rewritten)", expect_head=old_head)


def test_a_record_stored_without_an_entry_is_detected(repo, db):
    trace = live_audit()[0]
    tamper(
        db,
        insert(t.traces).values(
            trace_id="trc_orphan",
            case_id=trace.case_id,
            proposal_id=trace.proposal.id,
            graph_builder="x",
            json=trace.model_dump_json(),
        ),
    )
    r = failed(db, "trace trc_orphan is stored but was never logged")
    assert r.first_bad_seq is None  # no entry is bad; a record is missing one


def test_a_logged_record_that_was_removed_is_detected(repo, db):
    tid = trace_id_at(db, 4)
    tamper(
        db,
        delete(t.graph_edges).where(t.graph_edges.c.trace_id == tid),
        delete(t.graph_nodes).where(t.graph_nodes.c.trace_id == tid),
        delete(t.traces).where(t.traces.c.trace_id == tid),
    )
    failed(db, "is logged but no longer stored", seq=4)


def test_a_record_logged_twice_is_detected(repo, db):
    first = read_entries(db)[0]
    with db.engine.begin() as conn:
        AuditLog(db, lambda: T).append(conn, EntryKind.TRACE, first.ref_id, "{}")
    failed(db, f"is already logged at seq {first.seq}", seq=5)


def test_an_unknown_entry_kind_is_detected(repo, db):
    with db.engine.begin() as conn:
        AuditLog(db, lambda: T).append(conn, EntryKind.TRACE, "trc_x", "{}")
    tamper(db, update(t.audit_log).where(t.audit_log.c.seq == 5).values(kind="memo"))
    rechain(db, 5)
    failed(db, "unknown entry kind 'memo'", seq=5)
