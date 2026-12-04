"""Stage 3: detect conflicting claims. STUB.

Conflicts run before policy so that a later conflict resolver can decide which value
policy is evaluated on. The stub's step summary says it did not look, so the empty list
is never mistaken for "checked and found nothing".
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import StepKind
from core.engine.context import AuditContext
from core.engine.stage import StageOutput


class StubConflictDetector:
    name: ClassVar[str] = "stub_conflicts"
    version: ClassVar[str] = "0.1.0"
    step_kind: ClassVar[StepKind | None] = StepKind.DETECT_CONFLICTS
    writes: ClassVar[frozenset[str]] = frozenset({"conflicts"})

    def run(self, ctx: AuditContext) -> StageOutput:
        return StageOutput(
            summary="Conflict detection is not implemented yet (stub); nothing was compared.",
            updates={"conflicts": ()},
        )
