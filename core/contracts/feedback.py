"""Post-decision records: what actually happened (ADR-009).

Outcome and ErrorAttribution (``core.contracts.attribution``) are separate, append-only
records that point at a trace by ``trace_id``. The trace itself is never modified after
the verdict. Attribution judges *both* parties: the agent's proposal and the auditor's
verdict, so we can measure what the auditor adds (bad proposals caught) and what it
costs (good proposals blocked).
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import AwareDatetime, Field

from core.contracts.common import CaseId, Contract, Decision, FieldPath, ScalarValue, Slug
from core.contracts.ids import OutcomeId, TraceId
from core.contracts.trace import AuditTrace
from core.contracts.verdict import Verdict, VerdictCode

if TYPE_CHECKING:  # attribution builds on this module
    from core.contracts.attribution import ErrorAttribution


class Outcome(Contract):
    id: OutcomeId
    trace_id: TraceId
    case_id: CaseId
    observed_at: AwareDatetime
    target: FieldPath = Field(description="Same target as the trace's Prediction, if any.")
    actual: ScalarValue = Field(description="Observed value of the target, e.g. true = defaulted.")
    revealed_facts: dict[FieldPath, ScalarValue] = Field(
        default_factory=dict,
        description="Ground-truth field values revealed after the fact (may be partial).",
    )
    reported_by: Slug = Field(description="Who reported the outcome, e.g. 'simulator'.")


class DecisionCorrectness(StrEnum):
    CORRECT_APPROVE = "correct_approve"
    CORRECT_DENY = "correct_deny"
    FALSE_APPROVE = "false_approve"
    FALSE_DENY = "false_deny"
    ESCALATED = "escalated"  # judged separately (was escalation warranted?)
    BLOCKED = "blocked"  # a BLOCK verdict; judged separately (was the block warranted?)


EXPECTED_DECISION = {
    DecisionCorrectness.CORRECT_APPROVE: Decision.APPROVE,
    DecisionCorrectness.FALSE_APPROVE: Decision.APPROVE,
    DecisionCorrectness.CORRECT_DENY: Decision.DENY,
    DecisionCorrectness.FALSE_DENY: Decision.DENY,
    DecisionCorrectness.ESCALATED: Decision.ESCALATE_TO_HUMAN,
}


def verdict_correctness_fits(correctness: DecisionCorrectness, verdict: Verdict) -> bool:
    """Can a verdict be judged this way? A BLOCK is judged as BLOCKED, an escalation as
    ESCALATED; an allowed action is judged like the decision it let run."""
    if verdict.code is VerdictCode.BLOCK:
        return correctness is DecisionCorrectness.BLOCKED
    if verdict.code is VerdictCode.ESCALATE_TO_HUMAN:
        return correctness is DecisionCorrectness.ESCALATED
    return EXPECTED_DECISION.get(correctness) is verdict.proposed_decision


WRONG = frozenset({DecisionCorrectness.FALSE_APPROVE, DecisionCorrectness.FALSE_DENY})


def validate_feedback(
    trace: AuditTrace,
    outcome: Outcome,
    attribution: ErrorAttribution | None = None,
) -> None:
    """Cross-record checks one model can't do alone. Raises ValueError listing all problems."""
    errors: list[str] = []
    if outcome.trace_id != trace.trace_id:
        errors.append(f"outcome.trace_id {outcome.trace_id} != {trace.trace_id}")
    if outcome.case_id != trace.case_id:
        errors.append(f"outcome.case_id {outcome.case_id} != {trace.case_id}")
    if trace.prediction is not None and outcome.target != trace.prediction.target:
        errors.append(f"outcome.target {outcome.target} != prediction {trace.prediction.target}")
    if attribution is not None:
        if attribution.trace_id != trace.trace_id:
            errors.append("attribution.trace_id does not match the trace")
        if attribution.outcome_id != outcome.id:
            errors.append("attribution.outcome_id does not match the outcome")
        proposed = trace.proposal.proposed_decision
        if EXPECTED_DECISION.get(attribution.proposal_correctness) is not proposed:
            errors.append(
                f"proposal correctness {attribution.proposal_correctness} impossible for {proposed}"
            )
        if not verdict_correctness_fits(attribution.verdict_correctness, trace.verdict):
            errors.append(
                f"verdict correctness {attribution.verdict_correctness} impossible for "
                f"{trace.verdict.code}"
            )
        nodes = trace.nodes()
        blamed = [c.node_id for c in attribution.causes]
        for game in (attribution.verdict_game, attribution.proposal_game):
            blamed += [p.node_id for p in game.players] if game is not None else []
        errors += [
            f"attribution blames {n}, which is not in the trace"
            for n in dict.fromkeys(blamed)
            if n is not None and n not in nodes
        ]
    if errors:
        raise ValueError("feedback errors:\n  - " + "\n  - ".join(errors))
