"""The append-only, hash-chained audit log (ADR-035).

Every trace, outcome, feedback record, learning-ledger update, error attribution and
audit event stored in the audit database gets one log entry, written in the
same transaction as the record. An entry holds the hash of the record's exact stored
bytes (``payload_hash``) and the hash of the entry before it (``prev_hash``); its own
``entry_hash`` covers all of that. So:

- editing a stored trace or outcome no longer matches its entry's ``payload_hash``;
- editing an entry no longer matches its ``entry_hash``;
- removing, inserting or reordering entries breaks a ``prev_hash`` link or the sequence;
- removing entries *from the end* leaves a valid, shorter chain. Only an anchor kept
  elsewhere (an earlier ``head``) catches that, so ``verify_log`` accepts one.

SQLite triggers refuse UPDATE and DELETE on the log, the traces and the outcomes
(defence in depth). ``verify_log`` does not rely on them: it assumes an attacker with
write access to the file, and checks everything from the bytes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ValidationError
from sqlalchemy import Connection, func, insert, select

from core.contracts import (
    AuditEvent,
    AuditTrace,
    ErrorAttribution,
    FeedbackRecord,
    LedgerEntry,
    Outcome,
    ToolCapture,
    canonical_json,
    content_hash,
)
from core.storage import Database
from core.storage import schema as t

#: ``prev_hash`` of the first entry.
GENESIS = "sha256:" + "0" * 64


class EntryKind(StrEnum):
    TRACE = "trace"  # ref_id: trace_id; payload: traces.json
    OUTCOME = "outcome"  # ref_id: outcome id; payload: outcomes.json
    FEEDBACK = "feedback"  # ref_id: feedback id; payload: feedback.json
    LEARNING = "learning"  # ref_id: ledger entry id; payload: learning_ledger.json
    ATTRIBUTION = "attribution"  # ref_id: attribution id; payload: attributions.json
    EVENT = "event"  # ref_id: audit event id; payload: audit_events.json
    CAPTURE = "capture"  # ref_id: capture id; payload: captures.json


#: The stored model of each entry kind, re-validated by ``verify_log``.
MODELS: dict[str, type[BaseModel]] = {
    EntryKind.TRACE.value: AuditTrace,
    EntryKind.OUTCOME.value: Outcome,
    EntryKind.FEEDBACK.value: FeedbackRecord,
    EntryKind.LEARNING.value: LedgerEntry,
    EntryKind.ATTRIBUTION.value: ErrorAttribution,
    EntryKind.EVENT.value: AuditEvent,
    EntryKind.CAPTURE.value: ToolCapture,
}


@dataclass(frozen=True)
class LogEntry:
    seq: int
    kind: str
    ref_id: str
    payload_hash: str
    prev_hash: str
    entry_hash: str
    recorded_at: str  # ISO 8601, hashed exactly as stored

    def expected_hash(self) -> str:
        return entry_hash(
            self.seq, self.kind, self.ref_id, self.payload_hash, self.prev_hash, self.recorded_at
        )


def entry_hash(
    seq: int, kind: str, ref_id: str, payload_hash: str, prev_hash: str, recorded_at: str
) -> str:
    return content_hash(
        canonical_json(
            {
                "seq": seq,
                "kind": kind,
                "ref_id": ref_id,
                "payload_hash": payload_hash,
                "prev_hash": prev_hash,
                "recorded_at": recorded_at,
            }
        )
    )


def payload_hash(stored_json: str) -> str:
    """Hash of a record exactly as stored (any changed byte changes it)."""
    return content_hash(stored_json)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class AuditLog:
    """Appends entries; ``GraphRepository`` calls ``append`` inside its own transaction."""

    def __init__(self, db: Database, clock: Callable[[], datetime] = _utcnow) -> None:
        self._db = db
        self._clock = clock

    def append(self, conn: Connection, kind: EntryKind, ref_id: str, stored_json: str) -> LogEntry:
        last = conn.execute(
            select(t.audit_log.c.seq, t.audit_log.c.entry_hash)
            .order_by(t.audit_log.c.seq.desc())
            .limit(1)
        ).first()
        seq = 1 if last is None else last.seq + 1
        prev = GENESIS if last is None else last.entry_hash
        recorded_at = self._clock().isoformat()
        p_hash = payload_hash(stored_json)
        entry = LogEntry(
            seq=seq,
            kind=kind.value,
            ref_id=ref_id,
            payload_hash=p_hash,
            prev_hash=prev,
            entry_hash=entry_hash(seq, kind.value, ref_id, p_hash, prev, recorded_at),
            recorded_at=recorded_at,
        )
        conn.execute(insert(t.audit_log).values(**entry.__dict__))
        return entry

    def entries(self) -> tuple[LogEntry, ...]:
        return read_entries(self._db)

    def head(self) -> str:
        """The latest entry hash (GENESIS for an empty log): the anchor to keep elsewhere."""
        with self._db.engine.connect() as conn:
            row = conn.execute(
                select(t.audit_log.c.entry_hash).order_by(t.audit_log.c.seq.desc()).limit(1)
            ).first()
        return GENESIS if row is None else row.entry_hash

    def __len__(self) -> int:
        with self._db.engine.connect() as conn:
            return int(conn.execute(select(func.count()).select_from(t.audit_log)).scalar() or 0)


def read_entries(db: Database) -> tuple[LogEntry, ...]:
    with db.engine.connect() as conn:
        rows = conn.execute(select(t.audit_log).order_by(t.audit_log.c.seq)).all()
    return tuple(
        LogEntry(r.seq, r.kind, r.ref_id, r.payload_hash, r.prev_hash, r.entry_hash, r.recorded_at)
        for r in rows
    )


@dataclass(frozen=True)
class LogReport:
    ok: bool
    entries: int
    head: str
    errors: tuple[str, ...] = ()
    first_bad_seq: int | None = None
    anchor_seq: int | None = None  # where the expected head was found, if one was given

    def render(self) -> str:
        status = "OK" if self.ok else "FAILED"
        lines = [f"audit log {status}: {self.entries} entries, head {self.head}"]
        if self.anchor_seq is not None:
            lines.append(f"  anchor found at seq {self.anchor_seq}")
        if self.first_bad_seq is not None:
            lines.append(f"  first bad entry: seq {self.first_bad_seq}")
        lines += [f"  - {e}" for e in self.errors]
        return "\n".join(lines)


def verify_log(db: Database, expect_head: str | None = None) -> LogReport:
    """Check the whole chain and every record it covers. Never raises on tampering."""
    entries = read_entries(db)
    errors: list[str] = []
    bad: list[int] = []

    def fail(seq: int | None, message: str) -> None:
        errors.append(message)
        if seq is not None:
            bad.append(seq)

    prev = GENESIS
    for i, e in enumerate(entries, start=1):
        if e.seq != i:
            fail(e.seq, f"seq {e.seq}: expected seq {i} (an entry was removed or inserted)")
        if e.prev_hash != prev:
            fail(e.seq, f"seq {e.seq}: prev_hash does not link to the entry before it")
        if e.entry_hash != e.expected_hash():
            fail(e.seq, f"seq {e.seq}: entry_hash does not match the entry's contents")
        prev = e.entry_hash
    head = entries[-1].entry_hash if entries else GENESIS

    with db.engine.connect() as conn:
        stored = {
            EntryKind.TRACE.value: {
                r.trace_id: r.json
                for r in conn.execute(select(t.traces.c.trace_id, t.traces.c.json))
            },
            EntryKind.OUTCOME.value: {
                r.id: r.json for r in conn.execute(select(t.outcomes.c.id, t.outcomes.c.json))
            },
            EntryKind.FEEDBACK.value: {
                r.id: r.json for r in conn.execute(select(t.feedback.c.id, t.feedback.c.json))
            },
            EntryKind.LEARNING.value: {
                r.id: r.json
                for r in conn.execute(select(t.learning_ledger.c.id, t.learning_ledger.c.json))
            },
            EntryKind.ATTRIBUTION.value: {
                r.id: r.json
                for r in conn.execute(select(t.attributions.c.id, t.attributions.c.json))
            },
            EntryKind.EVENT.value: {
                r.id: r.json
                for r in conn.execute(select(t.audit_events.c.id, t.audit_events.c.json))
            },
            EntryKind.CAPTURE.value: {
                r.id: r.json for r in conn.execute(select(t.captures.c.id, t.captures.c.json))
            },
        }
    logged: dict[tuple[str, str], int] = {}
    for e in entries:
        key = (e.kind, e.ref_id)
        if key in logged:
            fail(e.seq, f"seq {e.seq}: {e.kind} {e.ref_id} is already logged at seq {logged[key]}")
            continue
        logged[key] = e.seq
        rows = stored.get(e.kind)
        if rows is None:
            fail(e.seq, f"seq {e.seq}: unknown entry kind {e.kind!r}")
            continue
        text = rows.get(e.ref_id)
        if text is None:
            fail(e.seq, f"seq {e.seq}: {e.kind} {e.ref_id} is logged but no longer stored")
        elif payload_hash(text) != e.payload_hash:
            fail(e.seq, f"seq {e.seq}: stored {e.kind} {e.ref_id} was changed after it was logged")
        else:
            problem = _revalidate(e.kind, text)
            if problem:
                fail(e.seq, f"seq {e.seq}: stored {e.kind} {e.ref_id} is invalid: {problem}")
    errors += _feedback_column_errors(db)
    errors += _event_column_errors(db)
    errors += _capture_column_errors(db)
    for kind, rows in stored.items():
        for ref in sorted(rows):
            if (kind, ref) not in logged:
                fail(None, f"{kind} {ref} is stored but was never logged")

    anchor_seq = None
    if expect_head is not None:
        anchor_seq = next((e.seq for e in entries if e.entry_hash == expect_head), None)
        if anchor_seq is None and expect_head != GENESIS:
            fail(None, f"expected head {expect_head} is not in the chain (truncated or rewritten)")
    return LogReport(
        ok=not errors,
        entries=len(entries),
        head=head,
        errors=tuple(errors),
        first_bad_seq=min(bad) if bad else None,
        anchor_seq=anchor_seq,
    )


def _feedback_column_errors(db: Database) -> list[str]:
    """The feedback table's lookup columns (used to pick calibration windows) must agree
    with the logged JSON, or a window could be skewed without touching a hashed byte."""
    errors: list[str] = []
    with db.engine.connect() as conn:
        rows = conn.execute(
            select(
                t.feedback.c.id,
                t.feedback.c.outcome_id,
                t.feedback.c.trace_id,
                t.feedback.c.raw_confidence,
                t.feedback.c.proposal_correct,
                t.feedback.c.json,
            )
        ).all()
    for r in rows:
        try:
            rec = FeedbackRecord.model_validate_json(r.json)
        except ValidationError:
            continue  # reported by the payload check
        correct = None if rec.proposal_correct is None else int(rec.proposal_correct)
        if (r.outcome_id, r.trace_id, r.raw_confidence, r.proposal_correct) != (
            rec.outcome_id,
            rec.trace_id,
            rec.raw_confidence,
            correct,
        ):
            errors.append(f"feedback {r.id}: lookup columns disagree with the stored record")
    return errors


def _event_column_errors(db: Database) -> list[str]:
    """An event's lookup columns (which audit, its position, its kind) decide an audit's
    status, so they must agree with the logged JSON."""
    errors: list[str] = []
    with db.engine.connect() as conn:
        rows = conn.execute(
            select(
                t.audit_events.c.id,
                t.audit_events.c.trace_id,
                t.audit_events.c.seq,
                t.audit_events.c.kind,
                t.audit_events.c.json,
            )
        ).all()
    for r in rows:
        try:
            ev = AuditEvent.model_validate_json(r.json)
        except ValidationError:
            continue  # reported by the payload check
        if (r.id, r.trace_id, r.seq, r.kind) != (ev.id, ev.trace_id, ev.seq, ev.body.kind):
            errors.append(f"event {r.id}: lookup columns disagree with the stored record")
    return errors


def _capture_column_errors(db: Database) -> list[str]:
    """A capture's lookup columns (session, tool, target) pick the captures the auditor
    uses as evidence, so they must agree with the logged JSON."""
    errors: list[str] = []
    with db.engine.connect() as conn:
        rows = conn.execute(
            select(
                t.captures.c.id,
                t.captures.c.session,
                t.captures.c.tool,
                t.captures.c.target,
                t.captures.c.json,
            )
        ).all()
    for r in rows:
        try:
            cap = ToolCapture.model_validate_json(r.json)
        except ValidationError:
            continue  # reported by the payload check
        if (r.id, r.session, r.tool, r.target) != (cap.id, cap.session, cap.tool, cap.target):
            errors.append(f"capture {r.id}: lookup columns disagree with the stored record")
    return errors


def _revalidate(kind: str, text: str) -> str | None:
    model = MODELS[kind]
    try:
        model.model_validate_json(text)
    except ValidationError as exc:
        return f"{exc.error_count()} validation error(s)"
    return None
