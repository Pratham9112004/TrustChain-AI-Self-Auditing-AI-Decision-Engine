"""Audit stages, in pipeline order.

Real: reference resolution (with the case-file sweep), observation, claim verification,
omission detection. Still stubs: conflicts, policy, completeness, confidence, decide.
"""

from __future__ import annotations

from core.engine.stage import Stage
from core.engine.stages.confidence import DEFAULT_ESCALATION_THRESHOLD, StubConfidence
from core.engine.stages.conflicts import StubConflictDetector
from core.engine.stages.evidence import ReferenceResolver
from core.engine.stages.missing import StubCompletenessChecker
from core.engine.stages.observe import Observer
from core.engine.stages.omissions import OmissionDetector
from core.engine.stages.policy import StubPolicyEvaluator
from core.engine.stages.trace import TraceAssembler
from core.engine.stages.verdict import StubDecider
from core.engine.stages.verify import ClaimVerifier
from core.verification.freetext import FreeTextVerifier


def default_stages(
    escalation_threshold: float = DEFAULT_ESCALATION_THRESHOLD,
    *,
    free_text: FreeTextVerifier | None = None,
) -> list[Stage]:
    """resolve -> observe -> verify -> omissions -> conflicts -> policy -> missing info
    -> confidence -> verdict -> trace."""
    return [
        ReferenceResolver(),
        Observer(),
        ClaimVerifier(free_text),
        OmissionDetector(),
        StubConflictDetector(),
        StubPolicyEvaluator(),
        StubCompletenessChecker(),
        StubConfidence(escalation_threshold),
        StubDecider(),
        TraceAssembler(),
    ]


__all__ = [
    "ClaimVerifier",
    "Observer",
    "OmissionDetector",
    "ReferenceResolver",
    "StubCompletenessChecker",
    "StubConfidence",
    "StubConflictDetector",
    "StubDecider",
    "StubPolicyEvaluator",
    "TraceAssembler",
    "default_stages",
]
