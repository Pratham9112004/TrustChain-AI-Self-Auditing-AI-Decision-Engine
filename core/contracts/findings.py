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
    OmissionId,
    RuleId,
    VerificationId,
)


class VerificationStatus(StrEnum):
    SUPPORTED = "supported"  # the claim's own citations (or a recomputation) back it
    CONTRADICTED = "contradicted"  # the claim's own citations say something incompatible
    UNSUPPORTED = "unsupported"  # not established; ``reason`` says why


class UnsupportedReason(StrEnum):
    """Why a claim could not be established. Set exactly when the status is UNSUPPORTED."""

    NO_RESOLVABLE_CITATION = "no_resolvable_citation"  # observed claim, no citation resolved
    CITATION_SILENT = "citation_silent"  # cited evidence says nothing about the claim
    CITATION_OTHER_FIELD = "citation_other_field"  # cited evidence is about another field
    AMBIGUOUS_EXCERPT = "ambiguous_excerpt"  # several candidate values, none matching
    UNPARSEABLE = "unparseable"  # the claim's value can't be read as its declared type
    DERIVATION_UNKNOWN = "derivation_unknown"  # no declared derivation to recompute with
    DERIVATION_INPUT_UNSUPPORTED = "derivation_input_unsupported"  # an input isn't SUPPORTED
    DERIVATION_NOT_RECOMPUTABLE = "derivation_not_recomputable"  # inputs not all observed
    LLM_ABSTAINED = "llm_abstained"  # the LLM verifier found no decisive evidence
    LLM_CITATION_INVALID = "llm_citation_invalid"  # an LLM citation failed validation
    LLM_MALFORMED_RESPONSE = "llm_malformed_response"  # the LLM answer could not be parsed


#: Reasons only the LLM layer may give (and the only ones it gives when unsupported).
LLM_REASONS = frozenset(
    {
        UnsupportedReason.LLM_ABSTAINED,
        UnsupportedReason.LLM_CITATION_INVALID,
        UnsupportedReason.LLM_MALFORMED_RESPONSE,
    }
)


class VerificationLayer(StrEnum):
    DETERMINISTIC = "deterministic"  # code: field maps, typed matching, recomputation
    LLM = "llm"  # an LLM entailment check with validated citations; never overrides code


class EvidenceQuote(Contract):
    """A verbatim span of an evidence excerpt: ``evidence.content[start:end] == quote``.

    The contract checks the shape; the trace checks the quote against the evidence it
    embeds, so a fabricated span cannot be stored (principle 9).
    """

    evidence_id: EvidenceId
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    quote: NonEmptyText

    @model_validator(mode="after")
    def _shape(self) -> EvidenceQuote:
        if self.end <= self.start:
            raise ValueError(f"quote span end {self.end} must be after start {self.start}")
        if len(self.quote) != self.end - self.start:
            raise ValueError(
                f"quote has {len(self.quote)} characters but spans {self.end - self.start}"
            )
        return self


class ClaimVerification(Contract):
    """The auditor's check of one agent claim against the evidence the claim cites.

    A decisive status needs grounds the auditor produced itself: its *own* observations
    (``obs_``, read through a domain field map or recomputed), or quotes of the cited
    evidence (a typed parse of an unmapped excerpt, or a validated LLM citation). The
    check never relies on the agent's reading. Whether the claim agrees with evidence it
    did *not* cite is a separate question, answered by ``Conflict`` records.
    """

    id: VerificationId
    claim_id: AgentClaimId
    status: VerificationStatus
    reason: UnsupportedReason | None = Field(
        default=None, description="Why the claim is UNSUPPORTED; None for decisive statuses."
    )
    layer: VerificationLayer
    observation_ids: tuple[ObservationId, ...] = Field(
        default=(), description="Auditor observations the claim was compared with."
    )
    citations: tuple[EvidenceQuote, ...] = Field(
        default=(), description="Verbatim spans of the cited evidence the decision rests on."
    )
    checked_evidence_ids: tuple[EvidenceId, ...] = Field(
        default=(), description="Cited evidence the auditor resolved and examined."
    )
    method: Slug = Field(description="Comparison procedure, e.g. 'field_map_match'.")
    method_version: Version
    explanation: NonEmptyText

    @model_validator(mode="after")
    def _consistent(self) -> ClaimVerification:
        who = f"verification {self.id}"
        unsupported = self.status is VerificationStatus.UNSUPPORTED
        if unsupported != (self.reason is not None):
            raise ValueError(f"{who}: a reason is given exactly when the status is unsupported")
        if unsupported and (self.observation_ids or self.citations):
            raise ValueError(f"{who}: an unsupported claim has no observations or citations")
        if not unsupported and not (self.observation_ids or self.citations):
            raise ValueError(f"{who}: {self.status} needs observation_ids or citations")
        if self.layer is VerificationLayer.LLM:
            if self.observation_ids:
                raise ValueError(f"{who}: the LLM layer compares with citations, not observations")
            if unsupported and self.reason not in LLM_REASONS:
                raise ValueError(f"{who}: reason {self.reason} cannot come from the LLM layer")
        elif self.reason in LLM_REASONS:
            raise ValueError(f"{who}: reason {self.reason} needs the LLM layer")
        if self.reason is UnsupportedReason.NO_RESOLVABLE_CITATION and self.checked_evidence_ids:
            raise ValueError(f"{who}: a claim with no resolvable citation had nothing to check")
        checked = set(self.checked_evidence_ids)
        stray = sorted({q.evidence_id for q in self.citations} - checked)
        if stray:
            raise ValueError(f"{who}: quotes evidence it did not check: {stray}")
        return self


class Omission(Contract):
    """A material fact the auditor observed in the case file that the agent never claimed.

    "Material" is declared by the domain (verification pack), optionally only when the
    observed value meets a condition, e.g. a sanctions hit that is ``true``.
    """

    id: OmissionId
    field: FieldPath
    observation_ids: tuple[ObservationId, ...] = Field(min_length=1)
    condition: NonEmptyText = Field(description="Why the field is material, e.g. 'value == true'.")
    description: NonEmptyText

    @model_validator(mode="after")
    def _unique(self) -> Omission:
        if len(set(self.observation_ids)) != len(self.observation_ids):
            raise ValueError(f"omission {self.id}: duplicate observation ids")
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
