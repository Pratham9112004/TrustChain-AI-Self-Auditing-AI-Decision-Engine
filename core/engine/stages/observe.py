"""Stage ``observe``: the auditor reads its own observations through the pack's field map.

The reading and the derivations live in ``core.verification.observe``; this stage runs
them over the case's evidence and records what was read (ADR-021).
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import StepKind
from core.engine.context import AuditContext
from core.engine.stage import StageOutput
from core.verification.observe import FieldMapReader, derive_observations, read_observations


class Observer:
    """Stage ``observe``: the auditor's own reading of the case's evidence."""

    name: ClassVar[str] = "field_map_observer"
    version: ClassVar[str] = "1.0.0"
    step_kind: ClassVar[StepKind | None] = StepKind.OBSERVE
    writes: ClassVar[frozenset[str]] = frozenset({"observations"})

    def run(self, ctx: AuditContext) -> StageOutput:
        pack = ctx.pack
        if pack is None:
            return StageOutput(
                summary=(
                    f"No verification pack for task kind {ctx.proposal.task.kind!r}; the "
                    "auditor read no observations of its own."
                ),
                updates={"observations": ()},
            )
        reader = FieldMapReader(pack, ctx.sources, ctx.evidence)
        read = read_observations(reader, ctx.evidence)
        derived, notes = derive_observations(pack, read)
        observations = tuple(sorted(read, key=lambda o: o.id)) + tuple(derived)
        used = sorted({e for o in read for e in o.evidence_ids})
        summary = (
            f"Read {len(read)} observation(s) from {len(used)} of {len(ctx.evidence)} "
            f"evidence item(s) with pack {pack.version}; derived {len(derived)}."
        )
        if notes:
            summary += " Not derived: " + "; ".join(notes) + "."
        return StageOutput(
            summary=summary, updates={"observations": observations}, inputs=tuple(used)
        )
