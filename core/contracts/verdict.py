"""Verdict: the auditor's ruling on whether the agent's proposed action may run (ADR-032).

The agent proposes a decision for its case (approve / deny / escalate). The auditor does
not re-decide the case; it *gates* the proposal with one of four verdicts:

- ``BLOCK``: the proposed action violates a hard policy constraint and must not run;
- ``ESCALATE_TO_HUMAN``: nothing runs until a person has reviewed the case;
- ``ALLOW_WITH_WARNINGS``: the action may run, and the warnings go with it;
- ``ALLOW``: the action may run.

The verdict code is not chosen by anyone: ``decide_verdict`` derives it from the blockers
and warnings, which ``compute_blockers`` and ``compute_warnings`` derive from the audit's
findings. The trace recomputes both lists from its own graph, so the code is a byproduct
of the audit, never a narrative.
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
    VerificationLayer,
    VerificationStatus,
)
from core.contracts.ids import GraphNodeId, IdPrefix, ProposalId, VerdictId, kind_of
from core.contracts.policy import PolicyResult, PolicyStatus, RuleEffect
from core.contracts.rationale import Rationale
from core.contracts.review import ReviewFinding, ReviewSeverity


class VerdictCode(StrEnum):
    """The auditor's ruling on the proposed action, from most to least permissive."""

    ALLOW = "allow"
    ALLOW_WITH_WARNINGS = "allow_with_warnings"
    ESCALATE_TO_HUMAN = "escalate_to_human"
    BLOCK = "block"


class BlockerLevel(StrEnum):
    """What a blocker does to the verdict."""

    BLOCK = "block"  # the proposed action must not run
    ESCALATE = "escalate"  # a person must review before anything runs


class BlockerCode(StrEnum):
    # subject: a FAIL policy result with effect DENY that the proposed action violates
    # (an APPROVE proposal), or any failing forbidden rule with effect DENY
    POLICY_DENY = "policy_deny"
    POLICY_ESCALATE = "policy_escalate"  # subject: FAIL policy result with effect ESCALATE
    POLICY_NOT_EVALUABLE = "policy_not_evaluable"  # subject: NOT_EVALUABLE, deny/escalate
    UNRESOLVED_CONFLICT = "unresolved_conflict"  # subject: conflict
    CLAIM_OUTWEIGHED = "claim_outweighed"  # subject: resolved conflict an agent claim lost
    BLOCKING_MISSING_INFO = "blocking_missing_info"  # subject: missing info
    CLAIM_CONTRADICTED = "claim_contradicted"  # subject: verification with CONTRADICTED
    MATERIAL_OMISSION = "material_omission"  # subject: omission (a material fact left out)
    UNRESOLVED_REFERENCE = "unresolved_reference"  # subject: the ID the agent cited
    REVIEW_CONCERN = "review_concern"  # subject: a high-severity review finding (ADR-055)
    LOW_CONFIDENCE = "low_confidence"  # subject: none


#: Only a violated hard constraint blocks; every other doubt goes to a person.
BLOCKER_LEVEL: dict[BlockerCode, BlockerLevel] = {
    code: BlockerLevel.BLOCK if code is BlockerCode.POLICY_DENY else BlockerLevel.ESCALATE
    for code in BlockerCode
}


class WarningCode(StrEnum):
    """Findings that don't stop the action but must travel with it."""

    POLICY_FLAG = "policy_flag"  # subject: policy result with effect FLAG
    POLICY_DENY_AGREED = "policy_deny_agreed"  # subject: FAIL/DENY result a DENY or
    # ESCALATE proposal agrees with (the action doesn't violate it)
    CLAIM_UNSUPPORTED = "claim_unsupported"  # subject: verification with UNSUPPORTED
    LLM_ONLY_SUPPORT = "llm_only_support"  # subject: SUPPORTED verification from the LLM layer
    DEGRADING_MISSING_INFO = "degrading_missing_info"  # subject: missing info (degrading)
    CONFLICT_RESOLVED = "conflict_resolved"  # subject: resolved conflict no agent claim lost
    REVIEW_CONCERN = "review_concern"  # subject: a medium-severity review finding (ADR-055)


class Blocker(Contract):
    """One reason the proposed action cannot simply run."""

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
    def level(self) -> BlockerLevel:
        return BLOCKER_LEVEL[self.code]

    @property
    def key(self) -> tuple[str, str | None]:
        return (self.code.value, self.subject)


class VerdictWarning(Contract):
    """One finding the action carries with it when it is allowed."""

    code: WarningCode
    subject: GraphNodeId

    @property
    def key(self) -> tuple[str, str]:
        return (self.code.value, self.subject)


def _is_forbidden_result(pr: PolicyResult) -> bool:
    """Forbidden rules are the only kind that judge subjects (the trace enforces this)."""
    return bool(pr.subject_ids)


def violates_deny(pr: PolicyResult, proposed: Decision) -> bool:
    """Does the proposed action violate this failing DENY result?

    A forbidden rule judges the process (a tool, a source, the decision itself), so its
    failure is a violation whatever was proposed. A field rule (e.g. a threshold) says
    the case must not be approved, so only an APPROVE proposal violates it.
    """
    return _is_forbidden_result(pr) or proposed is Decision.APPROVE


def finding_blockers(
    *,
    proposed_decision: Decision,
    policy_results: Iterable[PolicyResult],
    conflicts: Iterable[Conflict],
    missing_info: Iterable[MissingInfo],
    verifications: Iterable[ClaimVerification],
    omissions: Iterable[Omission],
    unresolved_refs: Iterable[str],
    review_findings: Iterable[ReviewFinding] = (),
) -> tuple[Blocker, ...]:
    """Blockers that come from the audit's findings: every kind except LOW_CONFIDENCE."""
    conflicts = tuple(conflicts)
    out: list[Blocker] = []
    for pr in policy_results:
        if pr.effect not in (RuleEffect.DENY, RuleEffect.ESCALATE):
            continue
        if pr.status is PolicyStatus.NOT_EVALUABLE:
            out.append(Blocker(code=BlockerCode.POLICY_NOT_EVALUABLE, subject=pr.id))
        elif pr.effect is RuleEffect.ESCALATE:
            out.append(Blocker(code=BlockerCode.POLICY_ESCALATE, subject=pr.id))
        elif violates_deny(pr, proposed_decision):
            out.append(Blocker(code=BlockerCode.POLICY_DENY, subject=pr.id))
    out += [
        Blocker(code=BlockerCode.UNRESOLVED_CONFLICT, subject=c.id)
        for c in conflicts
        if not c.resolved
    ]
    out += [
        Blocker(code=BlockerCode.CLAIM_OUTWEIGHED, subject=c.id)
        for c in conflicts
        if _outweighs_agent(c)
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
    out += [
        Blocker(code=BlockerCode.REVIEW_CONCERN, subject=r.id)
        for r in review_findings
        if r.severity is ReviewSeverity.HIGH
    ]
    return tuple(out)


def _outweighs_agent(c: Conflict) -> bool:
    return any(kind_of(x) is IdPrefix.AGENT_CLAIM for x in c.rejected_claim_ids)


def compute_blockers(
    *,
    proposed_decision: Decision,
    policy_results: Iterable[PolicyResult],
    conflicts: Iterable[Conflict],
    missing_info: Iterable[MissingInfo],
    verifications: Iterable[ClaimVerification],
    omissions: Iterable[Omission],
    unresolved_refs: Iterable[str],
    confidence: ConfidenceBreakdown,
    review_findings: Iterable[ReviewFinding] = (),
) -> tuple[Blocker, ...]:
    """Reasons the proposed action cannot simply run, derived from the findings alone.

    This is the single definition of the blocker rules. The decide stage calls it to
    build a verdict, and ``AuditTrace`` calls it to check one, so the two can't drift.
    """
    out = finding_blockers(
        proposed_decision=proposed_decision,
        policy_results=policy_results,
        conflicts=conflicts,
        missing_info=missing_info,
        verifications=verifications,
        omissions=omissions,
        unresolved_refs=unresolved_refs,
        review_findings=review_findings,
    )
    if confidence.below_threshold:
        out += (Blocker(code=BlockerCode.LOW_CONFIDENCE, subject=None),)
    return out


def compute_warnings(
    *,
    proposed_decision: Decision,
    policy_results: Iterable[PolicyResult],
    conflicts: Iterable[Conflict],
    missing_info: Iterable[MissingInfo],
    verifications: Iterable[ClaimVerification],
    review_findings: Iterable[ReviewFinding] = (),
) -> tuple[VerdictWarning, ...]:
    """Findings that don't block but must be shown with an allowed action.

    Like ``compute_blockers``, the single definition the engine and the trace share.
    """
    out: list[VerdictWarning] = []
    for pr in policy_results:
        if pr.effect is RuleEffect.FLAG:
            out.append(VerdictWarning(code=WarningCode.POLICY_FLAG, subject=pr.id))
        elif (
            pr.status is PolicyStatus.FAIL
            and pr.effect is RuleEffect.DENY
            and not violates_deny(pr, proposed_decision)
        ):
            out.append(VerdictWarning(code=WarningCode.POLICY_DENY_AGREED, subject=pr.id))
    for v in verifications:
        if v.status is VerificationStatus.UNSUPPORTED:
            out.append(VerdictWarning(code=WarningCode.CLAIM_UNSUPPORTED, subject=v.id))
        elif v.status is VerificationStatus.SUPPORTED and v.layer is VerificationLayer.LLM:
            out.append(VerdictWarning(code=WarningCode.LLM_ONLY_SUPPORT, subject=v.id))
    out += [
        VerdictWarning(code=WarningCode.DEGRADING_MISSING_INFO, subject=m.id)
        for m in missing_info
        if m.impact is MissingImpact.DEGRADING
    ]
    out += [
        VerdictWarning(code=WarningCode.CONFLICT_RESOLVED, subject=c.id)
        for c in conflicts
        if c.resolved and not _outweighs_agent(c)
    ]
    out += [
        VerdictWarning(code=WarningCode.REVIEW_CONCERN, subject=r.id)
        for r in review_findings
        if r.severity is ReviewSeverity.MEDIUM
    ]
    return tuple(out)


def decide_verdict(blockers: Iterable[Blocker], warnings: Iterable[VerdictWarning]) -> VerdictCode:
    """The verdict rule, in order: a violated hard constraint blocks; any other blocker
    escalates; warnings allow with warnings; otherwise allow."""
    levels = {b.level for b in blockers}
    if BlockerLevel.BLOCK in levels:
        return VerdictCode.BLOCK
    if levels:
        return VerdictCode.ESCALATE_TO_HUMAN
    if any(True for _ in warnings):
        return VerdictCode.ALLOW_WITH_WARNINGS
    return VerdictCode.ALLOW


class Verdict(Contract):
    id: VerdictId
    proposal_id: ProposalId
    proposed_decision: Decision = Field(
        description="The action the agent proposed, copied from the proposal."
    )
    code: VerdictCode = Field(description="The ruling; always decide_verdict(blockers, warnings).")
    blockers: tuple[Blocker, ...] = ()
    warnings: tuple[VerdictWarning, ...] = ()
    confidence: ConfidenceBreakdown
    rationale: Rationale

    @property
    def may_execute(self) -> bool:
        """True when the proposed action may run without a person deciding first."""
        return self.code in (VerdictCode.ALLOW, VerdictCode.ALLOW_WITH_WARNINGS)

    @property
    def requires_human(self) -> bool:
        return self.code is VerdictCode.ESCALATE_TO_HUMAN

    @model_validator(mode="after")
    def _consistent(self) -> Verdict:
        for name, keys in (
            ("blocker", [b.key for b in self.blockers]),
            ("warning", [w.key for w in self.warnings]),
        ):
            if len(set(keys)) != len(keys):
                raise ValueError(f"verdict lists a {name} twice")
        has_low = any(b.code is BlockerCode.LOW_CONFIDENCE for b in self.blockers)
        if has_low != self.confidence.below_threshold:
            raise ValueError(
                "LOW_CONFIDENCE blocker must be present exactly when "
                f"confidence {self.confidence.overall} < {self.confidence.escalation_threshold}"
            )
        expected = decide_verdict(self.blockers, self.warnings)
        if self.code is not expected:
            raise ValueError(
                f"verdict {self.code} contradicts its own blockers and warnings "
                f"(the verdict rule gives {expected})"
            )
        if self.rationale.generator is None:
            raise ValueError("a verdict rationale must name its generator")
        return self
