"""Outcome adapters: how a deployment reports what actually happened (ADR-037).

Only generic adapters ship; one that knows a kind of decision registers next to them.
"""

from core.feedback import OutcomeAdapters
from plugins.outcomes.decision import RevealedDecisionAdapter


def default_outcome_adapters() -> OutcomeAdapters:
    return OutcomeAdapters([RevealedDecisionAdapter()])


__all__ = ["RevealedDecisionAdapter", "default_outcome_adapters"]
