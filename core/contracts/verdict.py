"""Verdict: the auditor's ruling on a proposal (ADR-007).

The auditor *gates* the agent's decision; it does not re-decide the task. So, on its own,
a Verdict guarantees:

- APPROVE only if the agent proposed APPROVE and nothing blocks it;
- DENY only if the agent proposed DENY, or a hard policy rule denies;
- ESCALATE_TO_HUMAN is always allowed (abstaining is never unsafe);
- a LOW_CONFIDENCE blocker exactly when confidence is below the threshold.

The trace additionally checks that ``blockers`` equals the blockers it recomputes from
the evidence graph, so the list is a byproduct of the audit, not a narrative.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from core.contracts.assessment import ConfidenceBreakdown
from core.contracts.common import Contract, Decision
from core.contracts.ids import GraphNodeId, ProposalId, VerdictId
from core.contracts.rationale import Rationale


class BlockerCode(StrEnum):
    POLICY_DENY = "policy_deny"  # subject: policy result with effect DENY
    POLICY_ESCALATE = "policy_escalate"  # subject: policy result with effect ESCALATE
    UNRESOLVED_CONFLICT = "unresolved_conflict"  # subject: conflict
    BLOCKING_MISSING_INFO = "blocking_missing_info"  # subject: missing info
    CLAIM_CONTRADICTED = "claim_contradicted"  # subject: verification with CONTRADICTED
    UNRESOLVED_REFERENCE = "unresolved_reference"  # subject: the ID the agent cited
    LOW_CONFIDENCE = "low_confidence"  # subject: none


class Blocker(Contract):
    """One reason the proposal cannot be approved as-is."""

    code: BlockerCode
    subject: GraphNodeId | None = Field(
        description=(
            "The graph node responsible, or for UNRESOLVED_REFERENCE the ID the agent "
            "cited that does not resolve. None only for LOW_CONFIDENCE."
        ),
    )

    @model_validator(mode="after")
    def _subject(self) -> Blocker:
        if (self.code is BlockerCode.LOW_CONFIDENCE) != (self.subject is None):
            raise ValueError("only LOW_CONFIDENCE blockers have no subject, and they never do")
        return self

    @property
    def key(self) -> tuple[str, str | None]:
        return (self.code.value, self.subject)


class Verdict(Contract):
    id: VerdictId
    proposal_id: ProposalId
    proposed_decision: Decision = Field(description="Copied from the proposal for consumers.")
    decision: Decision
    blockers: tuple[Blocker, ...] = ()
    confidence: ConfidenceBreakdown
    rationale: Rationale

    @property
    def agrees_with_proposal(self) -> bool:
        return self.decision is self.proposed_decision

    @model_validator(mode="after")
    def _safe(self) -> Verdict:
        keys = [b.key for b in self.blockers]
        if len(set(keys)) != len(keys):
            raise ValueError("verdict lists a blocker twice")
        has_low = any(b.code is BlockerCode.LOW_CONFIDENCE for b in self.blockers)
        if has_low != self.confidence.below_threshold:
            raise ValueError(
                "LOW_CONFIDENCE blocker must be present exactly when "
                f"confidence {self.confidence.overall} < {self.confidence.escalation_threshold}"
            )
        if self.decision is Decision.APPROVE:
            if self.proposed_decision is not Decision.APPROVE:
                raise ValueError(
                    "the auditor cannot APPROVE what the agent did not propose to approve"
                )
            if self.blockers:
                raise ValueError(
                    "APPROVE is not allowed with blockers: "
                    + ", ".join(f"{b.code}({b.subject})" for b in self.blockers)
                )
        if (
            self.decision is Decision.DENY
            and self.proposed_decision is not Decision.DENY
            and not any(b.code is BlockerCode.POLICY_DENY for b in self.blockers)
        ):
            raise ValueError("the auditor can only turn a proposal into DENY via a policy DENY")
        if self.rationale.generator is None:
            raise ValueError("a verdict rationale must name its generator")
        return self
