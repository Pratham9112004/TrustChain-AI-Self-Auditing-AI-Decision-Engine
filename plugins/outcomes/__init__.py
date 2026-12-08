"""Outcome adapters: how a deployment reports what actually happened (ADR-037).

Two generic adapters ship: ``revealed_decision`` (the right decision is revealed
directly) and ``decision_outcome`` (what happened after an agent went ahead with a
decision: it held up, or was reverted, failed or overruled).
"""

from core.feedback import OutcomeAdapters
from plugins.outcomes.decision import DecisionOutcomeAdapter, RevealedDecisionAdapter


def default_outcome_adapters() -> OutcomeAdapters:
    return OutcomeAdapters([RevealedDecisionAdapter(), DecisionOutcomeAdapter()])


__all__ = ["DecisionOutcomeAdapter", "RevealedDecisionAdapter", "default_outcome_adapters"]
