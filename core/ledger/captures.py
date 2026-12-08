"""The capture store: tool calls the harness observed, append-only and logged (ADR-064).

Each capture is stored and appended to the hash-chained log in one transaction, so a
capture the auditor later uses as evidence can't be edited without ``verify_log``
noticing. Recording the same call twice (same observer, session and call ID) is a no-op
that returns the stored capture.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from sqlalchemy import insert, select

from core.contracts import (
    MAX_CAPTURED_TEXT,
    IdPrefix,
    ToolCapture,
    canonical_json,
    content_hash,
    make_id,
)
from core.ledger.log import AuditLog, EntryKind
from core.storage import Database
from core.storage import schema as t


def _utcnow() -> datetime:
    return datetime.now(UTC)


def capture_id(observer: str, session: str, call_id: str) -> str:
    return make_id(IdPrefix.CAPTURE, observer, session, call_id)


def hashed_output(text: str, *, keep: bool = True) -> tuple[str | None, str, int]:
    """(the text to keep, or None; the hash of all of it; its length). Long text keeps
    its first ``MAX_CAPTURED_TEXT`` characters; the hash always covers the whole text."""
    kept = text[:MAX_CAPTURED_TEXT] if keep else None
    return kept, content_hash(text), len(text)


class CaptureStore:
    def __init__(self, db: Database, clock: Callable[[], datetime] = _utcnow) -> None:
        self._db = db
        self._clock = clock
        self.log = AuditLog(db, clock)

    def append(self, capture: ToolCapture) -> ToolCapture:
        """Store and log ``capture``; the stored one if this call was already recorded."""
        text = canonical_json(capture.model_dump(mode="json"))
        with self._db.engine.begin() as conn:
            existing = conn.execute(
                select(t.captures.c.json).where(t.captures.c.id == capture.id)
            ).first()
            if existing is not None:
                return ToolCapture.model_validate_json(existing.json)
            conn.execute(
                insert(t.captures).values(
                    id=capture.id,
                    session=capture.session,
                    tool=capture.tool,
                    target=capture.target,
                    json=text,
                )
            )
            self.log.append(conn, EntryKind.CAPTURE, capture.id, text)
        return capture

    def get(self, capture_id: str) -> ToolCapture | None:
        with self._db.engine.connect() as conn:
            row = conn.execute(
                select(t.captures.c.json).where(t.captures.c.id == capture_id)
            ).first()
        return None if row is None else ToolCapture.model_validate_json(row.json)

    def latest(
        self, tools: Iterable[str], target: str, *, since: datetime | None = None
    ) -> ToolCapture | None:
        """The most recent capture of one of ``tools`` acting on ``target`` (observed at
        or after ``since``, if given)."""
        tools = tuple(tools)
        with self._db.engine.connect() as conn:
            rows = conn.execute(
                select(t.captures.c.json)
                .where(t.captures.c.tool.in_(tools), t.captures.c.target == target)
                .order_by(t.captures.c.seq.desc())
            ).all()
        for r in rows:
            cap = ToolCapture.model_validate_json(r.json)
            if since is None or cap.observed_at >= since:
                return cap
            break  # newest first: the rest are older still
        return None

    def of_session(self, session: str, *, after: int = 0) -> list[tuple[int, ToolCapture]]:
        """A session's captures recorded after position ``after``, in order, with their
        positions (to resume from)."""
        with self._db.engine.connect() as conn:
            rows = conn.execute(
                select(t.captures.c.seq, t.captures.c.json)
                .where(t.captures.c.session == session, t.captures.c.seq > after)
                .order_by(t.captures.c.seq)
            ).all()
        return [(r.seq, ToolCapture.model_validate_json(r.json)) for r in rows]
