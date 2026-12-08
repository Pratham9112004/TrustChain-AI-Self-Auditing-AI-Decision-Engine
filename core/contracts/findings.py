"""What the auditor found while checking a proposal: verifications, conflicts, gaps."""

from __future__ import annotations

import math
from enum import StrEnum

from pydantic import Field, model_validator

from core.contracts.common import (
    Contract,
    FieldPath,
    NonEmptyText,
    Probability,
    ScalarValue,
    Slug,
    Version,
)
from core.contracts.ids import (
    AgentClaimId,
    ClaimId,
    ConflictId,
    EvidenceId,
    GraphNodeId,
    MissingInfoId,
    ObservationId,
    OmissionId,
    RuleId,
    SourceId,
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
    QUOTE_NOT_FOUND = "quote_not_found"  # a quoted text is not in the evidence it cites
    SELF_REPORTED_ONLY = "self_reported_only"  # backed only by sources the agent vouches for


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


class ConflictSide(Contract):
    """Usable claims of one field that agree with each other, and how much they weigh.

    ``weight`` is the sum, over the distinct evidence bases of the side, of the log-odds
    of each basis being right, from the declared source reliabilities (ADR-026).
    ``share`` is the side's softmax share of the conflict's total weight. Both rest on
    hand-set priors until outcomes calibrate them: a share is a weighting, not a
    probability that the side is true (principle 7).
    """

    claim_ids: tuple[ClaimId, ...] = Field(min_length=1)
    value: ScalarValue = Field(description="The side's value (that of its first claim).")
    unit: str | None = None
    source_ids: tuple[SourceId, ...] = Field(
        default=(), description="Distinct sources the side's claims are read from."
    )
    weight: float = Field(allow_inf_nan=False)
    share: Probability


class ConflictResolution(Contract):
    method: Slug = Field(description="Versioned resolution procedure, e.g. 'reliability_vote_v1'.")
    chosen_claim_id: ClaimId
    rationale: NonEmptyText


#: How far two softmax shares may differ from the recomputed ones (float rounding).
SHARE_TOLERANCE = 1e-9


def resolves(margin: float, min_margin: float) -> bool:
    """Whether a share margin settles a conflict. A tie never does, whatever the minimum."""
    return margin > 0 and margin >= min_margin


class Conflict(Contract):
    """Claims (auditor observations and/or SUPPORTED agent claims) that cannot all be true.

    A value mismatch found by the conflict detector lists its ``sides`` and the margin
    it was resolved with: it is resolved exactly when the top side's share beats the
    runner-up's by at least ``min_margin`` (and a tie never resolves), and then the
    chosen claim is on the top side.
    Otherwise it stays UNRESOLVED (``resolution`` is None) and blocks approval.
    """

    id: ConflictId
    kind: ConflictKind
    fields: tuple[FieldPath, ...] = Field(min_length=1)
    claim_ids: tuple[ClaimId, ...] = Field(min_length=2)
    severity: Probability = Field(description="0 = cosmetic, 1 = decision-changing.")
    description: NonEmptyText
    sides: tuple[ConflictSide, ...] = Field(
        default=(), description="The groups of agreeing claims, strongest first."
    )
    min_margin: Probability | None = Field(
        default=None, description="Share margin the resolution required (with sides only)."
    )
    resolution: ConflictResolution | None = Field(
        default=None, description="None means UNRESOLVED; unresolved conflicts block APPROVE."
    )

    @property
    def resolved(self) -> bool:
        return self.resolution is not None

    def side_of(self, claim_id: str) -> ConflictSide | None:
        return next((s for s in self.sides if claim_id in s.claim_ids), None)

    @property
    def rejected_claim_ids(self) -> tuple[str, ...]:
        """Claims on the losing sides of a resolved conflict (empty if unresolved)."""
        if self.resolution is None or not self.sides:
            return ()
        chosen = self.side_of(self.resolution.chosen_claim_id)
        return tuple(c for s in self.sides if s is not chosen for c in s.claim_ids)

    @model_validator(mode="after")
    def _consistent(self) -> Conflict:
        who = f"conflict {self.id}"
        if len(set(self.claim_ids)) != len(self.claim_ids):
            raise ValueError(f"{who}: duplicate claim ids")
        if len(set(self.fields)) != len(self.fields):
            raise ValueError(f"{who}: duplicate fields")
        if self.kind is ConflictKind.VALUE_MISMATCH and len(self.fields) != 1:
            raise ValueError(f"{who}: a value mismatch is about exactly one field")
        if self.resolution and self.resolution.chosen_claim_id not in self.claim_ids:
            raise ValueError(f"{who}: chosen claim is not part of the conflict")
        if self.sides or self.min_margin is not None:
            self._check_sides(who)
        return self

    def _check_sides(self, who: str) -> None:
        if self.kind is not ConflictKind.VALUE_MISMATCH:
            raise ValueError(f"{who}: only a value mismatch is split into sides")
        if len(self.sides) < 2 or self.min_margin is None:
            raise ValueError(f"{who}: a weighed conflict needs at least 2 sides and a min_margin")
        members = [c for s in self.sides for c in s.claim_ids]
        if sorted(members) != sorted(self.claim_ids):
            raise ValueError(f"{who}: the sides must split claim_ids, each claim on one side")
        top = max(s.weight for s in self.sides)
        expected = [math.exp(s.weight - top) for s in self.sides]
        total = sum(expected)
        if any(
            abs(s.share - e / total) > SHARE_TOLERANCE
            for s, e in zip(self.sides, expected, strict=True)
        ):
            raise ValueError(f"{who}: side shares are not the softmax of the side weights")
        shares = [s.share for s in self.sides]
        if shares != sorted(shares, reverse=True):
            raise ValueError(f"{who}: sides must be listed strongest first")
        clear = resolves(shares[0] - shares[1], self.min_margin)
        if clear != self.resolved:
            raise ValueError(
                f"{who}: margin {shares[0] - shares[1]:.4f} vs required {self.min_margin} "
                f"means it must be {'resolved' if clear else 'unresolved'}"
            )
        if self.resolution and self.resolution.chosen_claim_id not in self.sides[0].claim_ids:
            raise ValueError(f"{who}: the chosen claim must be on the strongest side")


class MissingImpact(StrEnum):
    BLOCKING = "blocking"  # the decision cannot be APPROVE without it
    DEGRADING = "degrading"  # lowers confidence only


class MissingReason(StrEnum):
    ABSENT = "absent"  # no claim from anyone
    UNVERIFIED = "unverified"  # only agent claims that failed verification
    DISPUTED = "disputed"  # usable values disagree and the conflict is unresolved
    UNCORROBORATED = "uncorroborated"  # read, but not from the sources a rule requires


class MissingInfo(Contract):
    """Information the decision needs but the audit could not establish, ranked.

    ``rank`` 1 is the single item that would most change the verdict. The ranking is a
    counterfactual over the findings (ADR-027): ``would_clear`` lists the current
    blockers that supplying this item (with a value every rule accepts) would remove,
    and ``unblocks`` says whether that would leave no blocker at all, apart from
    confidence, which is scored later. The trace recomputes both and the order.
    """

    id: MissingInfoId
    field: FieldPath
    reason: MissingReason
    required_by: tuple[RuleId, ...] = Field(
        default=(), description="Rules that needed this field. Empty = needed by the risk model."
    )
    impact: MissingImpact
    description: NonEmptyText
    rank: int = Field(default=1, ge=1, description="1 = the item that would change the most.")
    would_clear: tuple[GraphNodeId, ...] = Field(
        default=(), description="Current blockers' subjects this item would clear if supplied."
    )
    unblocks: bool = Field(
        default=False,
        description="Supplying this item alone would clear every blocker known before "
        "confidence scoring.",
    )
    suggested_sources: tuple[Slug, ...] = Field(
        default=(), description="Source types the domain field map reads this field from."
    )

    @model_validator(mode="after")
    def _unique(self) -> MissingInfo:
        for name, ids in (
            ("required_by", self.required_by),
            ("would_clear", self.would_clear),
            ("suggested_sources", self.suggested_sources),
        ):
            if len(set(ids)) != len(ids):
                raise ValueError(f"missing info {self.id}: {name} lists an item twice")
        if self.unblocks and not self.would_clear:
            raise ValueError(f"missing info {self.id}: unblocks, but would clear nothing")
        return self
