"""Outcome feedback and learning (ADR-037 to ADR-040): outcome adapters, source checks
against revealed facts, Beta reliability updates, rolling-window calibration and the
learning ledger."""

from core.feedback.adapter import (
    ContentJudge,
    OutcomeAdapter,
    OutcomeAdapterError,
    OutcomeAdapters,
    outcome_id,
)
from core.feedback.checks import check_sources
from core.feedback.loop import (
    DuplicateOutcomeError,
    LearningLoop,
    LearningSettings,
    learned_registry,
)

__all__ = [
    "ContentJudge",
    "DuplicateOutcomeError",
    "LearningLoop",
    "LearningSettings",
    "OutcomeAdapter",
    "OutcomeAdapterError",
    "OutcomeAdapters",
    "check_sources",
    "learned_registry",
    "outcome_id",
]
