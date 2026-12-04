"""Stage 6: confidence that the proposed decision is correct. STUB.

Nothing is scored yet, so the stub reports confidence 0.0 with a single ``not_computed``
component. That is below any positive threshold, so every skeleton verdict carries a
LOW_CONFIDENCE blocker and cannot approve. A placeholder like 1.0 would let unaudited
proposals through and would present an invented number as a probability (principle 7).
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import ConfidenceBreakdown, ConfidenceComponent, StepKind
from core.engine.context import AuditContext
from core.engine.stage import StageOutput

DEFAULT_ESCALATION_THRESHOLD = 0.5


class StubConfidence:
    name: ClassVar[str] = "stub_confidence"
    version: ClassVar[str] = "0.1.0"
    step_kind: ClassVar[StepKind | None] = StepKind.ASSESS_CONFIDENCE
    writes: ClassVar[frozenset[str]] = frozenset({"confidence"})

    def __init__(self, escalation_threshold: float = DEFAULT_ESCALATION_THRESHOLD) -> None:
        self.escalation_threshold = escalation_threshold

    def run(self, ctx: AuditContext) -> StageOutput:
        confidence = ConfidenceBreakdown(
            overall=0.0,
            method="stub_v0",
            components=(
                ConfidenceComponent(
                    name="not_computed",
                    value=0.0,
                    weight=1.0,
                    explanation="Confidence scoring is not implemented yet; 0.0 means unknown.",
                ),
            ),
            escalation_threshold=self.escalation_threshold,
        )
        return StageOutput(
            summary=(
                "Confidence scoring is not implemented yet (stub); reported 0.0, below the "
                f"escalation threshold {self.escalation_threshold}."
            ),
            updates={"confidence": confidence},
        )
