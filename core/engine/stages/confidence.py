"""Stage ``assess_confidence``: a decomposed, uncalibrated confidence score (ADR-029).

The formulas live in ``core.contracts.confidence`` because the trace recomputes them:
this stage only gathers the inputs the trace can't hold on its own, namely the
escalation threshold and the component weights (from the policy pack), and the
reliability of each of the case's source types (from the source priors). All of these
are recorded in the breakdown.
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import StepKind, score_confidence
from core.contracts.confidence import DEFAULT_ESCALATION_THRESHOLD, DEFAULT_WEIGHTS
from core.engine.context import AuditContext
from core.engine.stage import StageOutput


class EvidenceConfidence:
    name: ClassVar[str] = "evidence_confidence"
    version: ClassVar[str] = "1.0.0"
    step_kind: ClassVar[StepKind | None] = StepKind.ASSESS_CONFIDENCE
    writes: ClassVar[frozenset[str]] = frozenset({"confidence"})

    def __init__(self, escalation_threshold: float = DEFAULT_ESCALATION_THRESHOLD) -> None:
        """``escalation_threshold`` applies only when no policy pack sets one."""
        self.escalation_threshold = escalation_threshold

    def run(self, ctx: AuditContext) -> StageOutput:
        if ctx.policy is not None:
            threshold = ctx.policy.confidence.escalation_threshold
            weights = ctx.policy.confidence.weight_map()
        else:
            threshold = self.escalation_threshold
            weights = {k.value: w for k, w in DEFAULT_WEIGHTS.items()}
        types = sorted({s.source_type for s in ctx.sources})
        reliability = {t: ctx.reliability.prior(t).prior.mean for t in types}
        confidence = score_confidence(
            proposal=ctx.proposal,
            observations=ctx.observations,
            verifications=ctx.verifications,
            evidence=ctx.evidence,
            sources=ctx.sources,
            conflicts=ctx.conflicts,
            policy_rules=ctx.policy_rules,
            policy_results=ctx.policy_results,
            missing_info=ctx.missing_info,
            self_consistency=ctx.self_consistency,
            reliability=reliability,
            weights=weights,
            escalation_threshold=threshold,
        )
        parts = ", ".join(f"{c.name} {c.value:.2f}^{c.weight:g}" for c in confidence.components)
        side = "below" if confidence.below_threshold else "at or above"
        return StageOutput(
            summary=(
                f"Confidence {confidence.overall:.3f} ({confidence.calibration.value}, "
                f"{confidence.method}) = {parts}; {side} the escalation threshold {threshold}."
            ),
            updates={"confidence": confidence},
            inputs=tuple(r for c in confidence.components for r in c.refs),
        )
