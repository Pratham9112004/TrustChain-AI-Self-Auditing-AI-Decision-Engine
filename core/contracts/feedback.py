"""Post-decision records: what actually happened, and who was to blame (ADR-009).

Outcome and ErrorAttribution are separate, append-only records that point at a trace by
``trace_id``. The trace itself is never modified after the verdict. Attribution judges
*both* parties: the agent's proposal and the auditor's verdict, so we can measure what
the auditor adds (bad proposals caught) and what it costs (good proposals blocked).
"""

from __future__ import annotations

import math
from enum import StrEnum

from pydantic import AwareDatetime, Field, model_validator

from core.contracts.common import (
    CaseId,
    Contract,
    Decision,
    FieldPath,
    NonEmptyText,
    Probability,
    ScalarValue,
    Slug,
    Version,
)
from core.contracts.ids import AttributionId, GraphNodeId, IdPrefix, OutcomeId, TraceId, kind_of
from core.contracts.trace import AuditTrace
from core.contracts.verdict import Verdict, VerdictCode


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


class Party(StrEnum):
    """Who an error is attributed to."""

    AGENT = "agent"
    SOURCE = "source"
    AUDITOR = "auditor"
    POLICY = "policy"
    UNKNOWN = "unknown"


class ErrorCategory(StrEnum):
    AGENT_MISREPORTED_EVIDENCE = "agent_misreported_evidence"  # claim not backed by citations
    AGENT_REASONING_ERROR = "agent_reasoning_error"  # sound facts, wrong proposed decision
    SOURCE_UNRELIABLE = "source_unreliable"  # the source document itself was wrong
    EXTRACTION_ERROR = "extraction_error"  # source right, observation misread it
    VERIFICATION_ERROR = "verification_error"  # auditor mis-verified an agent claim
    CONFLICT_MISRESOLVED = "conflict_misresolved"
    MISSING_INFORMATION = "missing_information"
    POLICY_GAP = "policy_gap"  # the rules allowed a bad outcome
    RISK_MODEL_ERROR = "risk_model_error"
    CONFIDENCE_MISCALIBRATED = "confidence_miscalibrated"
    UNATTRIBUTED = "unattributed"  # an honest "we don't know"


#: For each category: the party it blames and the node kinds it may point at.
CATEGORY_RULES: dict[ErrorCategory, tuple[Party, frozenset[IdPrefix]]] = {
    ErrorCategory.AGENT_MISREPORTED_EVIDENCE: (
        Party.AGENT,
        frozenset({IdPrefix.AGENT_CLAIM, IdPrefix.TOOL_CALL, IdPrefix.PROPOSAL}),
    ),
    ErrorCategory.AGENT_REASONING_ERROR: (
        Party.AGENT,
        frozenset({IdPrefix.PROPOSAL, IdPrefix.AGENT_CLAIM}),
    ),
    ErrorCategory.SOURCE_UNRELIABLE: (
        Party.SOURCE,
        frozenset({IdPrefix.SOURCE, IdPrefix.EVIDENCE}),
    ),
    ErrorCategory.EXTRACTION_ERROR: (
        Party.AUDITOR,
        frozenset({IdPrefix.OBSERVATION, IdPrefix.EVIDENCE}),
    ),
    ErrorCategory.VERIFICATION_ERROR: (Party.AUDITOR, frozenset({IdPrefix.VERIFICATION})),
    ErrorCategory.CONFLICT_MISRESOLVED: (Party.AUDITOR, frozenset({IdPrefix.CONFLICT})),
    ErrorCategory.MISSING_INFORMATION: (Party.SOURCE, frozenset({IdPrefix.MISSING_INFO})),
    ErrorCategory.POLICY_GAP: (
        Party.POLICY,
        frozenset({IdPrefix.RULE, IdPrefix.POLICY_RESULT}),
    ),
    ErrorCategory.RISK_MODEL_ERROR: (Party.AUDITOR, frozenset({IdPrefix.PREDICTION})),
    ErrorCategory.CONFIDENCE_MISCALIBRATED: (Party.AUDITOR, frozenset({IdPrefix.VERDICT})),
    ErrorCategory.UNATTRIBUTED: (Party.UNKNOWN, frozenset()),
}


class AttributedCause(Contract):
    node_id: GraphNodeId | None = Field(
        description="Graph node blamed (in the attributed trace); None only for UNATTRIBUTED."
    )
    category: ErrorCategory
    weight: Probability = Field(description="Share of blame. Weights in one attribution sum to 1.")
    explanation: NonEmptyText

    @property
    def party(self) -> Party:
        return CATEGORY_RULES[self.category][0]

    @model_validator(mode="after")
    def _node_fits_category(self) -> AttributedCause:
        allowed = CATEGORY_RULES[self.category][1]
        if self.node_id is None:
            if allowed:
                raise ValueError(f"{self.category} must name the node it blames")
        elif kind_of(self.node_id) not in allowed:
            raise ValueError(
                f"{self.category} cannot blame a '{kind_of(self.node_id)}' node "
                f"(allowed: {sorted(p.value for p in allowed) or 'none'})"
            )
        return self


class ErrorAttribution(Contract):
    id: AttributionId
    trace_id: TraceId
    outcome_id: OutcomeId
    proposal_correctness: DecisionCorrectness = Field(
        description="Would the agent's proposed decision have been right?"
    )
    verdict_correctness: DecisionCorrectness = Field(description="Was the auditor's verdict right?")
    causes: tuple[AttributedCause, ...] = ()
    method: Slug = Field(description="Attribution algorithm, e.g. 'counterfactual_v1'.")
    method_version: Version
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _consistent(self) -> ErrorAttribution:
        wrong = {self.proposal_correctness, self.verdict_correctness} & WRONG
        if wrong and not self.causes:
            raise ValueError("a wrong decision needs at least one cause (UNATTRIBUTED is allowed)")
        if self.causes:
            total = sum(c.weight for c in self.causes)
            if not math.isclose(total, 1.0, abs_tol=1e-6):
                raise ValueError(f"cause weights must sum to 1, got {total}")
        return self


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
        errors += [
            f"attribution blames {c.node_id}, which is not in the trace"
            for c in attribution.causes
            if c.node_id is not None and c.node_id not in nodes
        ]
    if errors:
        raise ValueError("feedback errors:\n  - " + "\n  - ".join(errors))
