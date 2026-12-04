"""Audit stages. In Phase 1 every stage except reference resolution is a stub."""

from __future__ import annotations

from core.engine.stage import Stage
from core.engine.stages.confidence import DEFAULT_ESCALATION_THRESHOLD, StubConfidence
from core.engine.stages.conflicts import StubConflictDetector
from core.engine.stages.evidence import ReferenceResolver
from core.engine.stages.missing import StubCompletenessChecker
from core.engine.stages.policy import StubPolicyEvaluator
from core.engine.stages.trace import TraceAssembler
from core.engine.stages.verdict import StubDecider
from core.engine.stages.verify import StubClaimVerifier


def default_stages(
    escalation_threshold: float = DEFAULT_ESCALATION_THRESHOLD,
) -> list[Stage]:
    """evidence -> verify -> conflicts -> policy -> missing info -> confidence -> verdict
    -> trace."""
    return [
        ReferenceResolver(),
        StubClaimVerifier(),
        StubConflictDetector(),
        StubPolicyEvaluator(),
        StubCompletenessChecker(),
        StubConfidence(escalation_threshold),
        StubDecider(),
        TraceAssembler(),
    ]


__all__ = [
    "ReferenceResolver",
    "StubClaimVerifier",
    "StubCompletenessChecker",
    "StubConfidence",
    "StubConflictDetector",
    "StubDecider",
    "StubPolicyEvaluator",
    "TraceAssembler",
    "default_stages",
]
