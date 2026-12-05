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

from collections.abc import Iterable
from enum import StrEnum

from pydantic import Field, model_validator

from core.contracts.assessment import ConfidenceBreakdown
from core.contracts.common import Contract, Decision
from core.contracts.findings import (
    ClaimVerification,
    Conflict,
    MissingImpact,
    MissingInfo,
    Omission,
    VerificationStatus,
)
from core.contracts.ids import GraphNodeId, IdPrefix, ProposalId, VerdictId, kind_of
from core.contracts.policy import PolicyResult, RuleEffect
from core.contracts.rationale import Rationale


class BlockerCode(StrEnum):
    POLICY_DENY = "policy_deny"  # subject: policy result with effect DENY
    POLICY_ESCALATE = "policy_escalate"  # subject: policy result with effect ESCALATE
    UNRESOLVED_CONFLICT = "unresolved_conflict"  # subject: conflict
    CLAIM_OUTWEIGHED = "claim_outweighed"  # subject: resolved conflict an agent claim lost
    BLOCKING_MISSING_INFO = "blocking_missing_info"  # subject: missing info
    CLAIM_CONTRADICTED = "claim_contradicted"  # subject: verification with CONTRADICTED
    MATERIAL_OMISSION = "material_omission"  # subject: omission (a material fact left out)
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


_EFFECT_BLOCKER = {
    RuleEffect.DENY: BlockerCode.POLICY_DENY,
    RuleEffect.ESCALATE: BlockerCode.POLICY_ESCALATE,
}


def finding_blockers(
    *,
    policy_results: Iterable[PolicyResult],
    conflicts: Iterable[Conflict],
    missing_info: Iterable[MissingInfo],
    verifications: Iterable[ClaimVerification],
    omissions: Iterable[Omission],
    unresolved_refs: Iterable[str],
) -> tuple[Blocker, ...]:
    """Blockers that come from the audit's findings: every kind except LOW_CONFIDENCE."""
    conflicts = tuple(conflicts)
    out = [
        Blocker(code=_EFFECT_BLOCKER[pr.effect], subject=pr.id)
        for pr in policy_results
        if pr.effect in _EFFECT_BLOCKER
    ]
    out += [
        Blocker(code=BlockerCode.UNRESOLVED_CONFLICT, subject=c.id)
        for c in conflicts
        if not c.resolved
    ]
    out += [
        Blocker(code=BlockerCode.CLAIM_OUTWEIGHED, subject=c.id)
        for c in conflicts
        if any(kind_of(x) is IdPrefix.AGENT_CLAIM for x in c.rejected_claim_ids)
    ]
    out += [
        Blocker(code=BlockerCode.BLOCKING_MISSING_INFO, subject=m.id)
        for m in missing_info
        if m.impact is MissingImpact.BLOCKING
    ]
    out += [
        Blocker(code=BlockerCode.CLAIM_CONTRADICTED, subject=v.id)
        for v in verifications
        if v.status is VerificationStatus.CONTRADICTED
    ]
    out += [Blocker(code=BlockerCode.MATERIAL_OMISSION, subject=o.id) for o in omissions]
    out += [Blocker(code=BlockerCode.UNRESOLVED_REFERENCE, subject=ref) for ref in unresolved_refs]
    return tuple(out)


def compute_blockers(
    *,
    policy_results: Iterable[PolicyResult],
    conflicts: Iterable[Conflict],
    missing_info: Iterable[MissingInfo],
    verifications: Iterable[ClaimVerification],
    omissions: Iterable[Omission],
    unresolved_refs: Iterable[str],
    confidence: ConfidenceBreakdown,
) -> tuple[Blocker, ...]:
    """Reasons a proposal cannot be approved, derived from the audit's findings alone.

    This is the single definition of the blocker rules. The auditor engine calls it to
    build a verdict, and ``AuditTrace`` calls it to check one, so the two can't drift.
    """
    out = finding_blockers(
        policy_results=policy_results,
        conflicts=conflicts,
        missing_info=missing_info,
        verifications=verifications,
        omissions=omissions,
        unresolved_refs=unresolved_refs,
    )
    if confidence.below_threshold:
        out += (Blocker(code=BlockerCode.LOW_CONFIDENCE, subject=None),)
    return out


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
