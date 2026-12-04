"""What the auditor found while checking a proposal: verifications, conflicts, gaps."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from core.contracts.common import Contract, FieldPath, NonEmptyText, Probability, Slug, Version
from core.contracts.ids import (
    AgentClaimId,
    ClaimId,
    ConflictId,
    EvidenceId,
    MissingInfoId,
    ObservationId,
    RuleId,
    VerificationId,
)


class VerificationStatus(StrEnum):
    SUPPORTED = "supported"  # the claim's own citations (or recomputation) back it
    CONTRADICTED = "contradicted"  # the claim's own citations say something incompatible
    INSUFFICIENT = "insufficient"  # citations resolve but do not establish the claim
    UNGROUNDED = "ungrounded"  # cites no evidence the auditor could resolve, not derived


class ClaimVerification(Contract):
    """The auditor's check of one agent claim against the evidence the claim cites.

    The auditor compares the claim with its *own* observations (``obs_``) read from the
    cited evidence, so the check never relies on the agent's reading. Whether the claim
    agrees with evidence it did *not* cite is a separate question, answered by
    ``Conflict`` records.
    """

    id: VerificationId
    claim_id: AgentClaimId
    status: VerificationStatus
    observation_ids: tuple[ObservationId, ...] = Field(
        default=(), description="Auditor observations the claim was compared with."
    )
    checked_evidence_ids: tuple[EvidenceId, ...] = Field(
        default=(), description="Cited evidence the auditor resolved and examined."
    )
    method: Slug = Field(description="Comparison procedure, e.g. 'numeric_tolerance'.")
    method_version: Version
    explanation: NonEmptyText

    @model_validator(mode="after")
    def _consistent(self) -> ClaimVerification:
        decisive = (VerificationStatus.SUPPORTED, VerificationStatus.CONTRADICTED)
        if self.status in decisive and not self.observation_ids:
            raise ValueError(f"verification {self.id}: {self.status} needs observation_ids")
        if self.status is VerificationStatus.UNGROUNDED and (
            self.observation_ids or self.checked_evidence_ids
        ):
            raise ValueError(f"verification {self.id}: an ungrounded claim had nothing to check")
        return self


class ConflictKind(StrEnum):
    VALUE_MISMATCH = "value_mismatch"  # same field, incompatible values
    CROSS_FIELD_INCONSISTENCY = "cross_field_inconsistency"  # different fields that disagree


class ConflictResolution(Contract):
    method: Slug = Field(description="Versioned resolution procedure, e.g. 'reliability_vote_v1'.")
    chosen_claim_id: ClaimId
    rationale: NonEmptyText


class Conflict(Contract):
    """Claims (agent and/or auditor) that cannot all be true."""

    id: ConflictId
    kind: ConflictKind
    fields: tuple[FieldPath, ...] = Field(min_length=1)
    claim_ids: tuple[ClaimId, ...] = Field(min_length=2)
    severity: Probability = Field(description="0 = cosmetic, 1 = decision-changing.")
    description: NonEmptyText
    resolution: ConflictResolution | None = Field(
        default=None, description="None means UNRESOLVED; unresolved conflicts block APPROVE."
    )

    @property
    def resolved(self) -> bool:
        return self.resolution is not None

    @model_validator(mode="after")
    def _consistent(self) -> Conflict:
        if len(set(self.claim_ids)) != len(self.claim_ids):
            raise ValueError(f"conflict {self.id}: duplicate claim ids")
        if len(set(self.fields)) != len(self.fields):
            raise ValueError(f"conflict {self.id}: duplicate fields")
        if self.kind is ConflictKind.VALUE_MISMATCH and len(self.fields) != 1:
            raise ValueError(f"conflict {self.id}: a value mismatch is about exactly one field")
        if self.resolution and self.resolution.chosen_claim_id not in self.claim_ids:
            raise ValueError(f"conflict {self.id}: chosen claim is not part of the conflict")
        return self


class MissingImpact(StrEnum):
    BLOCKING = "blocking"  # the decision cannot be APPROVE without it
    DEGRADING = "degrading"  # lowers confidence only


class MissingReason(StrEnum):
    ABSENT = "absent"  # no claim from anyone
    UNVERIFIED = "unverified"  # only agent claims that failed verification


class MissingInfo(Contract):
    id: MissingInfoId
    field: FieldPath
    reason: MissingReason
    required_by: tuple[RuleId, ...] = Field(
        default=(), description="Rules that needed this field. Empty = needed by the risk model."
    )
    impact: MissingImpact
    description: NonEmptyText
