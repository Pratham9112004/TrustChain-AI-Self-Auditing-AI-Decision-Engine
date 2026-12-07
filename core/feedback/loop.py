"""The learning loop: outcomes in, reliability and calibration updates out (ADR-037 to ADR-040).

``LearningLoop.record(report)``:

1. loads the stored audit the report is about and lets the named outcome adapter read
   the payload into an ``Outcome`` (checked against the trace with ``validate_feedback``);
2. the adapter judges whether the proposed decision was right;
3. the revealed facts are compared with the auditor's per-source observations
   (``check_sources``);
4. the record keeps what the audit predicted: the raw score, and the probability the
   calibration model current *before* this outcome gives it (a prequential forecast);
5. every source type with checks gets a Beta update (prior + discounted counts) and a
   ledger entry; the new reliability registry is saved as a snapshot, so audits that
   use it can be replayed;
6. every ``refit_every`` judged outcomes, the calibrator is refit on the most recent
   ``window`` judged outcomes, with its own ledger entry.

The outcome, the feedback record and every ledger entry are appended to the
hash-chained audit log. All state (current reliability, current calibration model) is
read back from the ledger, so it survives restarts and has no second copy to drift.
Writes are serialized with a lock: one loop per database.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, insert, select

from core.contracts import (
    AuditedDecision,
    AuditTrace,
    BetaState,
    CalibratedConfidence,
    CalibrationModel,
    CalibrationPoint,
    FeedbackRecord,
    FeedbackResult,
    IdPrefix,
    LedgerEntry,
    LedgerKind,
    OutcomeReport,
    ReliabilityUpdate,
    SourceCheck,
    SourceTypePrior,
    calibration_update,
    make_id,
    validate_feedback,
)
from core.contracts.calibration import CalibrationSettings
from core.contracts.learning import CALIBRATION_SUBJECT
from core.evidence.reliability import SourceRegistry
from core.feedback.adapter import OutcomeAdapters
from core.feedback.checks import check_sources
from core.graph import GraphRepository
from core.ledger import EntryKind
from core.storage import schema as t
from core.verification.pack import PackRegistry


class DuplicateOutcomeError(ValueError):
    """The audit already has an outcome that was learned from."""


@dataclass(frozen=True)
class LearningSettings:
    #: Forgetting factor per check: old counts are multiplied by this before each new
    #: one, so a source's last ~1 / (1 - discount) checks dominate its reliability.
    discount: float = 0.98
    #: Refit the calibrator after every this many judged outcomes.
    refit_every: int = 10
    calibration: CalibrationSettings = field(default_factory=CalibrationSettings)

    def __post_init__(self) -> None:
        if not 0 < self.discount <= 1:
            raise ValueError("discount must be in (0, 1]")
        if self.refit_every < 1:
            raise ValueError("refit_every must be >= 1")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def learned_registry(base: SourceRegistry, states: dict[str, BetaState]) -> SourceRegistry:
    """``base`` with every learned source type replaced by its posterior."""
    priors = {p.source_type: p for p in base.priors}
    for source_type, st in states.items():
        priors[source_type] = SourceTypePrior(
            source_type=source_type,
            prior=st.posterior,
            note=(
                f"learned: prior {st.prior} + {st.correct:g} confirmed, {st.wrong:g} refuted "
                f"(discounted) over {st.checks} checks"
            ),
        )
    return SourceRegistry(priors.values(), default=base.default)


class LearningLoop:
    def __init__(
        self,
        repository: GraphRepository,
        base: SourceRegistry,
        adapters: OutcomeAdapters,
        *,
        packs: PackRegistry | None = None,
        settings: LearningSettings | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        """``base`` holds the hand-set priors learning starts from; ``packs`` give the
        field comparisons for source checks (inferred from the values without them)."""
        self._repo = repository
        self._db = repository.database
        self._base = base
        self._adapters = adapters
        self._packs = packs or PackRegistry()
        self.settings = settings or LearningSettings()
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[LedgerKind, tuple[int | None, list[LedgerEntry]]] = {}
        base.save(self._db)

    # ------------------------------------------------------------------ state

    def _latest(self, kind: LedgerKind) -> list[LedgerEntry]:
        """The latest ledger entry of ``kind`` per subject.

        Parsed entries are cached under the ledger's highest seq of that kind; the
        ledger is append-only, so an unchanged seq means unchanged entries (also when
        another process appended)."""
        lg = t.learning_ledger
        with self._db.engine.connect() as conn:
            top = conn.execute(select(func.max(lg.c.seq)).where(lg.c.kind == kind.value)).scalar()
            cached = self._cache.get(kind)
            if cached is not None and cached[0] == top:
                return cached[1]
            latest = (
                select(func.max(lg.c.seq).label("seq"))
                .where(lg.c.kind == kind.value)
                .group_by(lg.c.subject)
                .subquery()
            )
            rows = conn.execute(
                select(lg.c.json).where(lg.c.seq.in_(select(latest.c.seq))).order_by(lg.c.seq)
            ).all()
        entries = [LedgerEntry.model_validate_json(r.json) for r in rows]
        self._cache[kind] = (top, entries)
        return entries

    def states(self) -> dict[str, BetaState]:
        """Current learned reliability per source type (only types with checks)."""
        out: dict[str, BetaState] = {}
        for e in self._latest(LedgerKind.SOURCE_RELIABILITY):
            assert e.reliability is not None
            out[e.subject] = e.reliability.after
        return dict(sorted(out.items()))

    def registry(self) -> SourceRegistry:
        """The reliability registry audits should use now (the base until anything is learned)."""
        return learned_registry(self._base, self.states())

    def calibration(self) -> CalibrationModel | None:
        """The latest fitted calibration model (it may be inactive: method 'none')."""
        latest = self._latest(LedgerKind.CALIBRATION)
        if not latest:
            return None
        assert latest[-1].calibration is not None
        return latest[-1].calibration.after

    def calibration_models(self) -> dict[str, CalibrationModel]:
        """Every calibration model the ledger ever recorded, by version."""
        out: dict[str, CalibrationModel] = {}
        for e in self.ledger(LedgerKind.CALIBRATION):
            assert e.calibration is not None
            out[e.calibration.after.version] = e.calibration.after
        return out

    def calibration_in_force(self) -> dict[str, CalibrationModel]:
        """For each stored audit, the calibration model in force when it was decided: the
        latest one the audit log recorded before the trace (for attribution).

        The log's order, not timestamps: it is what the audit could have been shown, and a
        simulator that compresses time keeps it. Audits decided before any model are left
        out. (A feedback record names the model at *outcome* time instead, which may have
        learned from later audits.)
        """
        by_entry = {
            e.id: e.calibration.after
            for e in self.ledger(LedgerKind.CALIBRATION)
            if e.calibration is not None
        }
        out: dict[str, CalibrationModel] = {}
        current: CalibrationModel | None = None
        for entry in self._repo.log.entries():
            if entry.kind == EntryKind.LEARNING.value and entry.ref_id in by_entry:
                current = by_entry[entry.ref_id]
            elif entry.kind == EntryKind.TRACE.value and current is not None:
                out[entry.ref_id] = current
        return out

    @property
    def repository(self) -> GraphRepository:
        return self._repo

    @property
    def adapters(self) -> OutcomeAdapters:
        return self._adapters

    @property
    def packs(self) -> PackRegistry:
        return self._packs

    def calibrate(self, result: AuditedDecision) -> AuditedDecision:
        """``result`` with the current calibrated confidence attached, if a model is active."""
        model = self.calibration()
        if model is None or not model.active:
            return result
        raw = result.trace.verdict.confidence.overall
        probability = model.predict(raw)
        assert probability is not None
        return result.with_calibration(
            CalibratedConfidence(
                raw=raw,
                probability=probability,
                model=model.version,
                method=model.method,
                n_outcomes=model.n,
            )
        )

    def ledger(
        self, kind: LedgerKind | None = None, subject: str | None = None
    ) -> tuple[LedgerEntry, ...]:
        lg = t.learning_ledger
        query = select(lg.c.json).order_by(lg.c.seq)
        if kind is not None:
            query = query.where(lg.c.kind == kind.value)
        if subject is not None:
            query = query.where(lg.c.subject == subject)
        with self._db.engine.connect() as conn:
            rows = conn.execute(query).all()
        return tuple(LedgerEntry.model_validate_json(r.json) for r in rows)

    def records(self) -> tuple[FeedbackRecord, ...]:
        with self._db.engine.connect() as conn:
            rows = conn.execute(select(t.feedback.c.json).order_by(t.feedback.c.seq)).all()
        return tuple(FeedbackRecord.model_validate_json(r.json) for r in rows)

    def _judged_window(self, limit: int) -> list[CalibrationPoint]:
        """The ``limit`` most recent judged outcomes, oldest first."""
        fb = t.feedback
        with self._db.engine.connect() as conn:
            rows = conn.execute(
                select(fb.c.json)
                .where(fb.c.proposal_correct.is_not(None))
                .order_by(fb.c.seq.desc())
                .limit(limit)
            ).all()
        points = []
        for r in reversed(rows):
            rec = FeedbackRecord.model_validate_json(r.json)
            assert rec.proposal_correct is not None
            points.append(
                CalibrationPoint(
                    outcome_id=rec.outcome_id, raw=rec.raw_confidence, correct=rec.proposal_correct
                )
            )
        return points

    def _judged_count(self) -> int:
        fb = t.feedback
        with self._db.engine.connect() as conn:
            return int(
                conn.execute(
                    select(func.count()).select_from(fb).where(fb.c.proposal_correct.is_not(None))
                ).scalar()
                or 0
            )

    def _processed(self, trace_id: str) -> bool:
        with self._db.engine.connect() as conn:
            return (
                conn.execute(
                    select(t.feedback.c.id).where(t.feedback.c.trace_id == trace_id)
                ).first()
                is not None
            )

    # ------------------------------------------------------------------ learning

    def record(self, report: OutcomeReport) -> FeedbackResult:
        """Learn from one outcome. Raises KeyError for an unknown trace,
        ``DuplicateOutcomeError`` if the audit already has one, ``ValueError`` (incl.
        ``OutcomeAdapterError``) for a report that does not fit the audit."""
        with self._lock:
            trace = self._repo.load_trace(report.trace_id)
            adapter = self._adapters.get(report.adapter)
            outcome = adapter.outcome(report, trace)
            validate_feedback(trace, outcome)
            if self._processed(trace.trace_id):
                raise DuplicateOutcomeError(f"audit {trace.trace_id} already has an outcome")
            correct = adapter.judge(trace, outcome)
            pack = self._packs.for_task(trace.proposal.task.kind)
            checks = check_sources(trace, outcome.revealed_facts, pack)
            now = self._clock()

            model = self.calibration()
            raw = trace.verdict.confidence.overall
            calibrated = model.predict(raw) if model is not None and model.active else None
            record = FeedbackRecord(
                id=make_id(IdPrefix.FEEDBACK, outcome.id),
                outcome_id=outcome.id,
                trace_id=trace.trace_id,
                adapter=f"{adapter.name}@{adapter.version}",
                proposed_decision=trace.verdict.proposed_decision,
                verdict=trace.verdict.code,
                proposal_correct=correct,
                raw_confidence=raw,
                calibrated_confidence=calibrated,
                calibration_model=model.version if calibrated is not None and model else None,
                source_checks=checks,
                recorded_at=now,
            )

            with self._db.engine.connect() as conn:
                seq = int(conn.execute(select(func.max(t.learning_ledger.c.seq))).scalar() or 0)
            states = self.states()
            entries, registry = self._reliability_entries(
                trace, outcome.id, checks, states, seq, now
            )
            seq += len(entries)
            if correct is not None and (self._judged_count() + 1) % self.settings.refit_every == 0:
                entries.append(self._calibration_entry(record, model, seq + 1, now))

            registry.save(self._db)
            self._repo.add_outcome(outcome)
            self._append(record, entries)
            current = self.calibration()
            return FeedbackResult(
                outcome=outcome,
                record=record,
                ledger=tuple(entries),
                source_priors=registry.version,
                calibration_model=current.version
                if current is not None and current.active
                else None,
            )

    def _reliability_entries(
        self,
        trace: AuditTrace,
        outcome_id: str,
        checks: tuple[SourceCheck, ...],
        states: dict[str, BetaState],
        seq: int,
        now: datetime,
    ) -> tuple[list[LedgerEntry], SourceRegistry]:
        before_registry = learned_registry(self._base, states)
        new_states = dict(states)
        updates: list[tuple[str, BetaState, BetaState, tuple[SourceCheck, ...]]] = []
        for source_type in sorted({c.source_type for c in checks}):
            before = states.get(source_type) or BetaState(
                prior=self._base.prior(source_type).prior, correct=0.0, wrong=0.0, checks=0
            )
            mine = tuple(c for c in checks if c.source_type == source_type)
            after = before.updated(mine, self.settings.discount)
            new_states[source_type] = after
            updates.append((source_type, before, after, mine))
        after_registry = learned_registry(self._base, new_states)
        entries = [
            LedgerEntry(
                id=make_id(
                    IdPrefix.LEARNING_UPDATE, LedgerKind.SOURCE_RELIABILITY.value, st, outcome_id
                ),
                seq=seq + i,
                kind=LedgerKind.SOURCE_RELIABILITY,
                subject=st,
                triggered_by=(outcome_id,),
                created_at=now,
                reliability=ReliabilityUpdate(
                    source_type=st,
                    discount=self.settings.discount,
                    before=before,
                    after=after,
                    checks=mine,
                    registry_before=before_registry.version,
                    registry_after=after_registry.version,
                ),
            )
            for i, (st, before, after, mine) in enumerate(updates, start=1)
        ]
        return entries, after_registry

    def _calibration_entry(
        self,
        record: FeedbackRecord,
        model: CalibrationModel | None,
        seq: int,
        now: datetime,
    ) -> LedgerEntry:
        assert record.proposal_correct is not None
        cal = self.settings.calibration
        window = self._judged_window(cal.window - 1)
        window.append(
            CalibrationPoint(
                outcome_id=record.outcome_id,
                raw=record.raw_confidence,
                correct=record.proposal_correct,
            )
        )
        # The outcomes since the previous refit are what triggered this one.
        triggered = tuple(p.outcome_id for p in window[-self.settings.refit_every :])
        return LedgerEntry(
            id=make_id(IdPrefix.LEARNING_UPDATE, LedgerKind.CALIBRATION.value, record.outcome_id),
            seq=seq,
            kind=LedgerKind.CALIBRATION,
            subject=CALIBRATION_SUBJECT,
            triggered_by=triggered,
            created_at=now,
            calibration=calibration_update(model, tuple(window), cal),
        )

    def _append(self, record: FeedbackRecord, entries: list[LedgerEntry]) -> None:
        """Feedback record and ledger entries, with their log entries, in one transaction."""
        with self._db.engine.begin() as conn:
            fb_seq = int(conn.execute(select(func.max(t.feedback.c.seq))).scalar() or 0) + 1
            record_json = record.model_dump_json()
            conn.execute(
                insert(t.feedback).values(
                    id=record.id,
                    seq=fb_seq,
                    outcome_id=record.outcome_id,
                    trace_id=record.trace_id,
                    raw_confidence=record.raw_confidence,
                    proposal_correct=(
                        None if record.proposal_correct is None else int(record.proposal_correct)
                    ),
                    json=record_json,
                )
            )
            self._repo.log.append(conn, EntryKind.FEEDBACK, record.id, record_json)
            for e in entries:
                entry_json = e.model_dump_json()
                conn.execute(
                    insert(t.learning_ledger).values(
                        id=e.id, seq=e.seq, kind=e.kind.value, subject=e.subject, json=entry_json
                    )
                )
                self._repo.log.append(conn, EntryKind.LEARNING, e.id, entry_json)
