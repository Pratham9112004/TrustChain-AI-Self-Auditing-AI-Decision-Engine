"""Stage 5: find information the decision needs but the audit could not establish. STUB.

It runs after policy so that it can report the fields that rules found missing.
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import StepKind
from core.engine.context import AuditContext
from core.engine.stage import StageOutput


class StubCompletenessChecker:
    name: ClassVar[str] = "stub_completeness"
    version: ClassVar[str] = "0.1.0"
    step_kind: ClassVar[StepKind | None] = StepKind.CHECK_COMPLETENESS
    writes: ClassVar[frozenset[str]] = frozenset({"missing_info"})

    def run(self, ctx: AuditContext) -> StageOutput:
        return StageOutput(
            summary="Missing-information checks are not implemented yet (stub).",
            updates={"missing_info": ()},
        )
