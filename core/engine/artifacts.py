"""Per-stage artifact store: the trace is assembled only from what was stored (ADR-033).

As an audit runs, the pipeline writes its inputs (the proposal, the policy snapshot, the
component versions, any self-consistency samples) and then every stage's output and audit
step to an ``ArtifactStore``, each as canonical JSON under its own content hash. The
trace assembler reads the trace's contents back from the store: it re-hashes every
record, checks the hash against the receipt the pipeline took when the record was
written, and re-validates the JSON as its contract type. Nothing reaches a trace that was
not stored, and a record altered after it was written fails the audit.

Records are keyed by ``(run_id, slot)``, and a slot is written once per run (the same
single-ownership rule as the pipeline's context slots, ADR-013).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import TypeAdapter
from sqlalchemy import insert, select

from core.contracts import (
    AuditStep,
    Claim,
    ClaimVerification,
    ComponentVersions,
    ConfidenceBreakdown,
    Conflict,
    DecisionProposal,
    Evidence,
    MissingInfo,
    Omission,
    PolicyResult,
    PolicyRule,
    ReviewFinding,
    SelfConsistency,
    Source,
    Verdict,
    canonical_json,
    content_hash,
)
from core.storage import Database
from core.storage import schema as t

#: Name of the pseudo-stage that records the audit's inputs (written before any stage).
INPUTS_STAGE = "inputs"
#: Prefix of the slots holding audit steps: ``step.01``, ``step.02`` ...
STEP_SLOT_PREFIX = "step."

#: The contract type of every storable slot; anything else is refused.
SLOT_TYPES: dict[str, Any] = {
    # inputs
    "proposal": DecisionProposal,
    "policy_rules": tuple[PolicyRule, ...],
    "component_versions": ComponentVersions,
    "self_consistency": SelfConsistency | None,
    # stage outputs
    "sources": tuple[Source, ...],
    "evidence": tuple[Evidence, ...],
    "unresolved_refs": tuple[str, ...],
    "observations": tuple[Claim, ...],
    "verifications": tuple[ClaimVerification, ...],
    "omissions": tuple[Omission, ...],
    "conflicts": tuple[Conflict, ...],
    "policy_results": tuple[PolicyResult, ...],
    "missing_info": tuple[MissingInfo, ...],
    "review_findings": tuple[ReviewFinding, ...],
    "confidence": ConfidenceBreakdown,
    "verdict": Verdict,
}

_ADAPTERS: dict[str, TypeAdapter[Any]] = {slot: TypeAdapter(tp) for slot, tp in SLOT_TYPES.items()}
_STEP_ADAPTER: TypeAdapter[AuditStep] = TypeAdapter(AuditStep)


class ArtifactError(ValueError):
    """A stored artifact is missing, written twice, or no longer what was written."""


def step_slot(order: int) -> str:
    return f"{STEP_SLOT_PREFIX}{order:02d}"


def _adapter(slot: str) -> TypeAdapter[Any]:
    if slot.startswith(STEP_SLOT_PREFIX):
        return _STEP_ADAPTER
    try:
        return _ADAPTERS[slot]
    except KeyError:
        raise ArtifactError(f"slot {slot!r} is not a storable artifact") from None


@dataclass(frozen=True)
class ArtifactRecord:
    run_id: str
    seq: int  # 0 for inputs, else the stage's position in the pipeline
    stage: str
    slot: str
    content_hash: str
    json: str  # canonical JSON of the value

    @classmethod
    def of(cls, run_id: str, seq: int, stage: str, slot: str, value: Any) -> ArtifactRecord:
        text = canonical_json(_adapter(slot).dump_python(value, mode="json"))
        return cls(run_id, seq, stage, slot, content_hash(text), text)


class ArtifactStore(Protocol):
    def put(self, record: ArtifactRecord) -> None:
        """Store a record; refuse a second record for the same (run_id, slot)."""
        ...

    def records(self, run_id: str) -> tuple[ArtifactRecord, ...]:
        """Every record of a run, ordered by (seq, slot)."""
        ...


class InMemoryArtifactStore:
    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], ArtifactRecord] = {}

    def put(self, record: ArtifactRecord) -> None:
        key = (record.run_id, record.slot)
        if key in self._rows:
            raise ArtifactError(f"run {record.run_id} already stored slot {record.slot!r}")
        self._rows[key] = record

    def records(self, run_id: str) -> tuple[ArtifactRecord, ...]:
        rows = [r for (rid, _), r in self._rows.items() if rid == run_id]
        return tuple(sorted(rows, key=lambda r: (r.seq, r.slot)))

    def replace(self, record: ArtifactRecord) -> None:
        """Overwrite a record in place. Only for tests that simulate tampering."""
        self._rows[(record.run_id, record.slot)] = record


class SqlArtifactStore:
    """Artifacts in the audit database (table ``audit_artifacts``)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def put(self, record: ArtifactRecord) -> None:
        with self._db.engine.begin() as conn:
            exists = conn.execute(
                select(t.audit_artifacts.c.slot).where(
                    t.audit_artifacts.c.run_id == record.run_id,
                    t.audit_artifacts.c.slot == record.slot,
                )
            ).first()
            if exists is not None:
                raise ArtifactError(f"run {record.run_id} already stored slot {record.slot!r}")
            conn.execute(
                insert(t.audit_artifacts).values(
                    run_id=record.run_id,
                    slot=record.slot,
                    seq=record.seq,
                    stage=record.stage,
                    content_hash=record.content_hash,
                    json=record.json,
                )
            )

    def records(self, run_id: str) -> tuple[ArtifactRecord, ...]:
        a = t.audit_artifacts.c
        with self._db.engine.connect() as conn:
            rows = conn.execute(
                select(t.audit_artifacts).where(a.run_id == run_id).order_by(a.seq, a.slot)
            ).all()
        return tuple(
            ArtifactRecord(r.run_id, r.seq, r.stage, r.slot, r.content_hash, r.json) for r in rows
        )


def load_artifacts(
    store: ArtifactStore, run_id: str, receipts: Mapping[str, str]
) -> dict[str, Any]:
    """Read a run's artifacts back, checked, as contract objects keyed by slot.

    ``receipts`` maps each slot to the hash taken when it was written. Every receipt must
    have a record, every record a receipt; each record's JSON must still hash to both,
    and must validate as its slot's type.
    """
    records = {r.slot: r for r in store.records(run_id)}
    if set(records) != set(receipts):
        raise ArtifactError(
            f"run {run_id}: stored slots {sorted(records)} != written slots {sorted(receipts)}"
        )
    out: dict[str, Any] = {}
    for slot, rec in records.items():
        actual = content_hash(rec.json)
        if actual != rec.content_hash or actual != receipts[slot]:
            raise ArtifactError(
                f"run {run_id}: artifact {slot!r} changed after it was written "
                f"(written {receipts[slot]}, now {actual})"
            )
        out[slot] = _adapter(slot).validate_json(rec.json)
    return out
