"""Outcome adapters: how each domain reports what actually happened (ADR-037)."""

from core.feedback import OutcomeAdapters
from plugins.outcomes.decision import RevealedDecisionAdapter
from plugins.outcomes.loan import LoanRepaymentAdapter


def default_outcome_adapters() -> OutcomeAdapters:
    return OutcomeAdapters([LoanRepaymentAdapter(), RevealedDecisionAdapter()])


__all__ = ["LoanRepaymentAdapter", "RevealedDecisionAdapter", "default_outcome_adapters"]
