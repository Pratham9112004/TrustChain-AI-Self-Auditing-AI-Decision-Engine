"""Stored error attributions: append-only, in the hash-chained audit log (ADR-044)."""

from __future__ import annotations

from sqlalchemy import func, insert, select

from core.contracts import ErrorAttribution, ReferenceMode, validate_feedback
from core.graph import GraphRepository
from core.ledger import EntryKind
from core.storage import schema as t


class AttributionConflictError(ValueError):
    """An attribution with this ID is already stored with other content."""


class AttributionStore:
    def __init__(self, repository: GraphRepository) -> None:
        self._repo = repository
        self._db = repository.database

    def add(self, attribution: ErrorAttribution) -> bool:
        """Store and log an attribution; False if the same record is already stored (only
        ``created_at`` may differ: a repeat of a deterministic computation, not a new one).

        Checked against its trace and outcome first (``validate_feedback``): the blamed
        nodes must be in the trace, and the correctness must fit what was decided.
        """
        trace = self._repo.load_trace(attribution.trace_id)
        outcome = next(
            (o for o in self._repo.load_outcomes(trace.trace_id) if o.id == attribution.outcome_id),
            None,
        )
        if outcome is None:
            raise KeyError(f"no stored outcome {attribution.outcome_id} for {trace.trace_id}")
        validate_feedback(trace, outcome, attribution)
        with self._db.engine.begin() as conn:
            row = conn.execute(
                select(t.attributions.c.json).where(t.attributions.c.id == attribution.id)
            ).first()
            if row is not None:
                stored = ErrorAttribution.model_validate_json(row.json)
                if stored != attribution.model_copy(update={"created_at": stored.created_at}):
                    raise AttributionConflictError(
                        f"attribution {attribution.id} is already stored with other content"
                    )
                return False
            seq = int(conn.execute(select(func.max(t.attributions.c.seq))).scalar() or 0) + 1
            body = attribution.model_dump_json()
            conn.execute(
                insert(t.attributions).values(
                    id=attribution.id,
                    seq=seq,
                    trace_id=attribution.trace_id,
                    outcome_id=attribution.outcome_id,
                    mode=attribution.reference_mode.value,
                    json=body,
                )
            )
            self._repo.log.append(conn, EntryKind.ATTRIBUTION, attribution.id, body)
        return True

    def all(self, mode: ReferenceMode | None = None) -> tuple[ErrorAttribution, ...]:
        """Every stored attribution, in the order they were recorded."""
        query = select(t.attributions.c.json).order_by(t.attributions.c.seq)
        if mode is not None:
            query = query.where(t.attributions.c.mode == mode.value)
        with self._db.engine.connect() as conn:
            rows = conn.execute(query).all()
        return tuple(ErrorAttribution.model_validate_json(r.json) for r in rows)

    def for_trace(self, trace_id: str) -> tuple[ErrorAttribution, ...]:
        with self._db.engine.connect() as conn:
            rows = conn.execute(
                select(t.attributions.c.json)
                .where(t.attributions.c.trace_id == trace_id)
                .order_by(t.attributions.c.seq)
            ).all()
        return tuple(ErrorAttribution.model_validate_json(r.json) for r in rows)
