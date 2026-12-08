"""The capture store (ADR-064): observed tool calls, append-only and on the log."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.exc import DatabaseError

from core.contracts import MAX_CAPTURED_TEXT, ToolCapture, content_hash
from core.ledger import CaptureStore, EntryKind, capture_id, hashed_output, read_entries
from core.ledger import verify_log as verify
from core.storage import Database
from core.storage import schema as t
from tests.ledger.test_log import tamper

T = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
OBSERVER = "claude_code.post_tool_use"


def cap(
    call_id: str = "t1",
    *,
    session: str = "s1",
    tool: str = "Bash",
    target: str | None = "pytest -q",
    output: str = "3 passed",
    at: datetime = T,
    ok: bool = True,
) -> ToolCapture:
    kept, digest, chars = hashed_output(output)
    return ToolCapture(
        id=capture_id(OBSERVER, session, call_id),
        observer=OBSERVER,
        session=session,
        call_id=call_id,
        tool=tool,
        target=target,
        input={"command": target},
        ok=ok,
        output=kept,
        output_hash=digest,
        output_chars=chars,
        observed_at=at,
    )


@pytest.fixture
def db():
    with Database() as database:
        yield database


@pytest.fixture
def store(db):
    return CaptureStore(db, clock=lambda: T)


def test_capture_ids_are_stable_and_prefixed():
    a = capture_id(OBSERVER, "s1", "t1")
    assert a == capture_id(OBSERVER, "s1", "t1")
    assert a.startswith("cap_")
    assert a != capture_id(OBSERVER, "s2", "t1")


def test_hashed_output_keeps_a_prefix_and_hashes_everything():
    text = "x" * (MAX_CAPTURED_TEXT + 10)
    kept, digest, chars = hashed_output(text)
    assert kept == "x" * MAX_CAPTURED_TEXT
    assert digest == content_hash(text)
    assert chars == MAX_CAPTURED_TEXT + 10
    assert hashed_output("secret", keep=False) == (None, content_hash("secret"), 6)


def test_a_capture_knows_when_its_output_was_cut():
    assert not cap().truncated
    assert cap(output="y" * (MAX_CAPTURED_TEXT + 1)).truncated
    assert not cap(output="").truncated


def test_kept_output_must_not_exceed_the_cap():
    with pytest.raises(ValidationError):
        ToolCapture.model_validate(cap().model_dump() | {"output": "z" * (MAX_CAPTURED_TEXT + 1)})


def test_append_stores_and_logs_once(store, db):
    c = cap()
    assert store.append(c) == c
    assert store.append(c.model_copy(update={"output": "forged"})) == c  # idempotent
    assert store.get(c.id) == c
    assert store.get("cap_missing") is None
    entries = read_entries(db)
    assert [(e.kind, e.ref_id) for e in entries] == [(EntryKind.CAPTURE, c.id)]
    assert verify(db).ok


def test_latest_picks_the_newest_matching_capture(store):
    store.append(cap("t1", output="1 failed", at=T))
    store.append(cap("t2", output="3 passed", at=T + timedelta(minutes=1)))
    store.append(cap("t3", target="ls", at=T + timedelta(minutes=2)))
    store.append(cap("t4", tool="Read", target="pytest -q", at=T + timedelta(minutes=3)))
    found = store.latest(("Bash", "PowerShell"), "pytest -q")
    assert found is not None and found.call_id == "t2"
    assert store.latest(("Bash",), "pytest -q", since=T + timedelta(seconds=30)).call_id == "t2"
    assert store.latest(("Bash",), "pytest -q", since=T + timedelta(minutes=5)) is None
    assert store.latest(("Bash",), "nothing") is None


def test_of_session_resumes_after_a_position(store):
    for i in range(3):
        store.append(cap(f"t{i}"))
    store.append(cap("other", session="s2"))
    rows = store.of_session("s1")
    assert [c.call_id for _, c in rows] == ["t0", "t1", "t2"]
    assert [c.call_id for _, c in store.of_session("s1", after=rows[0][0])] == ["t1", "t2"]
    assert store.of_session("s1", after=rows[-1][0]) == []


def test_captures_cannot_be_edited_or_deleted(store, db):
    store.append(cap())
    with pytest.raises(DatabaseError), db.engine.begin() as conn:
        conn.execute(update(t.captures).values(target="x"))


def test_an_edited_capture_fails_verification(store, db):
    c = store.append(cap())
    forged = c.model_copy(update={"output": "99 passed"}).model_dump_json()
    tamper(db, update(t.captures).where(t.captures.c.id == c.id).values(json=forged))
    report = verify(db)
    assert not report.ok and report.first_bad_seq == 1


def test_an_edited_lookup_column_fails_verification(store, db):
    """The JSON is intact, but the column the collector looks captures up by is not."""
    c = store.append(cap())
    tamper(db, update(t.captures).where(t.captures.c.id == c.id).values(target="pytest"))
    report = verify(db)
    assert not report.ok
    assert any("lookup columns disagree" in e for e in report.errors)
