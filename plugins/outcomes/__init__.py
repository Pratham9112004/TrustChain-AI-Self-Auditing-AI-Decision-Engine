"""Outcome adapters: how each domain reports what actually happened (ADR-037)."""

from core.feedback import OutcomeAdapters
from plugins.outcomes.code_review import ChangeOutcomeAdapter
from plugins.outcomes.decision import RevealedDecisionAdapter
from plugins.outcomes.loan import LoanRepaymentAdapter
from plugins.outcomes.refund import RefundResolutionAdapter
from plugins.outcomes.support_qa import AnswerFeedbackAdapter


def default_outcome_adapters() -> OutcomeAdapters:
    return OutcomeAdapters(
        [
            LoanRepaymentAdapter(),
            RevealedDecisionAdapter(),
            RefundResolutionAdapter(),
            ChangeOutcomeAdapter(),
            AnswerFeedbackAdapter(),
        ]
    )


__all__ = [
    "AnswerFeedbackAdapter",
    "ChangeOutcomeAdapter",
    "LoanRepaymentAdapter",
    "RefundResolutionAdapter",
    "RevealedDecisionAdapter",
    "default_outcome_adapters",
]
