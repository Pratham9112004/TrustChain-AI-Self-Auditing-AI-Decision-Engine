"""Audit stages, in pipeline order.

Reference resolution (with the case-file sweep), observation, claim verification,
omission detection, conflict detection, policy evaluation, missing information,
confidence, the verdict, and the trace assembler (which also writes the summary).
"""

from __future__ import annotations

from core.contracts.confidence import DEFAULT_ESCALATION_THRESHOLD
from core.engine.stage import Stage
from core.engine.stages.confidence import EvidenceConfidence
from core.engine.stages.conflicts import ConflictDetector
from core.engine.stages.evidence import ReferenceResolver
from core.engine.stages.missing import CompletenessChecker
from core.engine.stages.observe import Observer
from core.engine.stages.omissions import OmissionDetector
from core.engine.stages.policy import PolicyEvaluator
from core.engine.stages.trace import TraceAssembler
from core.engine.stages.verdict import VerdictEngine
from core.engine.stages.verify import ClaimVerifier
from core.explain import Summarizer
from core.verification.freetext import FreeTextVerifier


def default_stages(
    escalation_threshold: float = DEFAULT_ESCALATION_THRESHOLD,
    *,
    free_text: FreeTextVerifier | None = None,
    summarizer: Summarizer | None = None,
) -> list[Stage]:
    """resolve -> observe -> verify -> omissions -> conflicts -> policy -> missing info
    -> confidence -> verdict -> trace."""
    return [
        ReferenceResolver(),
        Observer(),
        ClaimVerifier(free_text),
        OmissionDetector(),
        ConflictDetector(),
        PolicyEvaluator(),
        CompletenessChecker(),
        EvidenceConfidence(escalation_threshold),
        VerdictEngine(),
        TraceAssembler(summarizer),
    ]


__all__ = [
    "ClaimVerifier",
    "CompletenessChecker",
    "ConflictDetector",
    "EvidenceConfidence",
    "Observer",
    "OmissionDetector",
    "PolicyEvaluator",
    "ReferenceResolver",
    "TraceAssembler",
    "VerdictEngine",
    "default_stages",
]
