"""The audit-event store: append-only, one hash-chained log entry per event (ADR-057)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import func, insert, select

from core.contracts import AuditEvent, EventBody, IdPrefix, canonical_json, make_id
from core.ledger.log import AuditLog, EntryKind
from core.storage import Database
from core.storage import schema as t


def _utcnow() -> datetime:
    return datetime.now(UTC)


class EventStore:
    def __init__(self, db: Database, clock: Callable[[], datetime] = _utcnow) -> None:
        self._db = db
        self._clock = clock
        self.log = AuditLog(db, clock)

    def append(self, trace_id: str, body: EventBody) -> AuditEvent:
        """Record ``body`` as the audit's next event, and log it, in one transaction.

        The audit must already be stored (the foreign key refuses an unknown trace)."""
        with self._db.engine.begin() as conn:
            last = conn.execute(
                select(func.max(t.audit_events.c.seq)).where(t.audit_events.c.trace_id == trace_id)
            ).scalar()
            seq = (last or 0) + 1
            at = self._clock()
            event = AuditEvent(
                id=make_id(
                    IdPrefix.EVENT, trace_id, seq, body.model_dump(mode="json"), at.isoformat()
                ),
                trace_id=trace_id,
                seq=seq,
                at=at,
                body=body,
            )
            text = canonical_json(event.model_dump(mode="json"))
            conn.execute(
                insert(t.audit_events).values(
                    id=event.id, trace_id=trace_id, seq=seq, kind=body.kind, json=text
                )
            )
            self.log.append(conn, EntryKind.EVENT, event.id, text)
        return event

    def of(self, trace_id: str) -> tuple[AuditEvent, ...]:
        """One audit's events, in order, re-validated."""
        with self._db.engine.connect() as conn:
            rows = conn.execute(
                select(t.audit_events.c.json)
                .where(t.audit_events.c.trace_id == trace_id)
                .order_by(t.audit_events.c.seq)
            ).all()
        return tuple(AuditEvent.model_validate_json(r.json) for r in rows)

    def all(self) -> dict[str, tuple[AuditEvent, ...]]:
        """Every audit's events, by trace ID."""
        with self._db.engine.connect() as conn:
            rows = conn.execute(
                select(t.audit_events.c.json).order_by(
                    t.audit_events.c.trace_id, t.audit_events.c.seq
                )
            ).all()
        out: dict[str, list[AuditEvent]] = {}
        for r in rows:
            ev = AuditEvent.model_validate_json(r.json)
            out.setdefault(ev.trace_id, []).append(ev)
        return {k: tuple(v) for k, v in out.items()}
