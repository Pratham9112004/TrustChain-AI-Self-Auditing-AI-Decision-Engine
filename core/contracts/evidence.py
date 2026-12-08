"""Source -> Evidence -> Claim: the provenance chain (principle 2).

- A **Source** is a document or record as received (a requirements file, a command
  output, an API response). The evidence store owns it; neither the agent nor the
  auditor can edit it.
- An **Evidence** item is a verbatim excerpt of one source, with provenance saying where
  in the source it came from and how it was extracted.
- A **Claim** is a structured assertion ``field = value``. Who asserted it is in the ID:
  ``clm_`` claims come from the agent and are hypotheses to verify; ``obs_`` claims
  (observations) are what the auditor itself read from evidence (ADR-002). A claim is
  either *observed* (cites evidence) or *derived* (computed from other claims, e.g. the
  share of a budget a service costs, by a named, versioned derivation).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from core.contracts.common import (
    CaseId,
    ContentHash,
    Contract,
    FieldPath,
    NonEmptyText,
    Probability,
    ScalarValue,
    Slug,
    Version,
)
from core.contracts.hashing import content_hash
from core.contracts.ids import ClaimId, EvidenceId, IdPrefix, SourceId, kind_of


class Source(Contract):
    id: SourceId
    source_type: Slug = Field(
        description="Domain-defined kind, e.g. 'doc.requirements', 'tool.benchmark'."
    )
    case_id: CaseId | None = Field(
        description=(
            "Case this source belongs to; None for shared reference data. The auditor only "
            "resolves references within the proposal's case."
        )
    )
    issuer: str | None = Field(default=None, description="Who produced the source, if known.")
    received_at: AwareDatetime = Field(description="When the store received the source.")
    as_of: AwareDatetime | None = Field(
        default=None, description="When the information was current (statement date, pull date)."
    )
    content_hash: ContentHash = Field(description="Hash of the raw source as received.")
    uri: str | None = Field(default=None, description="Where the raw source is stored.")


class ExtractionMethod(StrEnum):
    STRUCTURED_FIELD = "structured_field"  # read directly from a structured record
    RULE_BASED = "rule_based"  # deterministic parser / regex
    LLM = "llm"  # LLM extraction (temperature 0, cached; principle 5)
    MANUAL = "manual"  # entered by a human reviewer


#: RFC 6901 JSON Pointer: '' (the whole document) or '/token/token...' with '~0'/'~1' escapes.
JSON_POINTER = r"^(/([^~/]|~[01])*)*$"


class CharSpan(Contract):
    """Characters ``[start, end)`` of a text source. ``raw[start:end]`` is the excerpt."""

    kind: Literal["chars"] = "chars"
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> CharSpan:
        if self.end <= self.start:
            raise ValueError(f"char span end {self.end} must be after start {self.start}")
        return self


class JsonPointerSpan(Contract):
    """One value of a JSON source. The excerpt is the canonical JSON of that value."""

    kind: Literal["json_pointer"] = "json_pointer"
    pointer: Annotated[str, StringConstraints(pattern=JSON_POINTER, max_length=1024)]


#: Exactly where in the raw source an excerpt sits, so it can be re-read and re-checked.
Span = Annotated[CharSpan | JsonPointerSpan, Field(discriminator="kind")]


class Provenance(Contract):
    source_id: SourceId
    locator: NonEmptyText = Field(
        description="Location in the source, e.g. 'page=1;line=14' or 'field:gross_pay'."
    )
    span: Span | None = Field(
        default=None,
        description=(
            "Machine-checkable position of the excerpt in the raw source. Evidence ingested "
            "through an adapter always has one; the store re-reads it on ingest."
        ),
    )
    extraction_method: ExtractionMethod
    extractor: Slug = Field(description="Component that produced the excerpt.")
    extractor_version: Version
    extracted_at: AwareDatetime


class Evidence(Contract):
    id: EvidenceId
    content: NonEmptyText = Field(description="Verbatim excerpt of the source.")
    content_hash: ContentHash = Field(description="sha256 of `content`; verified on load.")
    provenance: Provenance

    @model_validator(mode="after")
    def _hash_matches_content(self) -> Evidence:
        expected = content_hash(self.content)
        if self.content_hash != expected:
            raise ValueError(
                f"evidence {self.id}: content_hash does not match content "
                f"(expected {expected}); the excerpt was altered or mis-hashed"
            )
        return self


class Claim(Contract):
    id: ClaimId = Field(description="'clm_' = asserted by the agent, 'obs_' = auditor observation.")
    field: FieldPath
    value: ScalarValue
    unit: str | None = None
    evidence_ids: tuple[EvidenceId, ...] = Field(
        default=(), description="Evidence cited for an observed claim."
    )
    derived_from: tuple[ClaimId, ...] = Field(
        default=(), description="Input claims of a derived claim (same author only)."
    )
    derivation: Slug | None = Field(
        default=None, description="Versioned derivation function, e.g. 'dti_v1'. Derived only."
    )
    confidence: Probability | None = Field(
        default=None,
        description=(
            "Author's confidence that the claim reflects its evidence/inputs. For agent "
            "claims this is self-reported and never trusted by the auditor. It is not the "
            "probability that the claim is TRUE; that depends on source reliability."
        ),
    )

    @property
    def author(self) -> IdPrefix:
        """``AGENT_CLAIM`` or ``OBSERVATION``: who asserted this claim."""
        return kind_of(self.id)

    @property
    def is_derived(self) -> bool:
        return bool(self.derived_from)

    @model_validator(mode="after")
    def _well_formed(self) -> Claim:
        if self.evidence_ids and self.derived_from:
            raise ValueError(f"claim {self.id}: is either observed or derived, not both")
        if self.derived_from and self.derivation is None:
            raise ValueError(f"claim {self.id}: derived claims must name their derivation")
        if self.derivation is not None and not self.derived_from:
            raise ValueError(f"claim {self.id}: derivation set but derived_from is empty")
        if self.id in self.derived_from:
            raise ValueError(f"claim {self.id}: cannot be derived from itself")
        foreign = [c for c in self.derived_from if kind_of(c) is not self.author]
        if foreign:
            # The auditor never builds on unverified agent assertions, and the agent
            # cannot see the auditor's observations (ADR-002).
            raise ValueError(f"claim {self.id}: derived from another author's claims {foreign}")
        if self.author is IdPrefix.OBSERVATION and not self.evidence_ids and not self.derived_from:
            raise ValueError(f"observation {self.id}: must cite evidence_ids or derived_from")
        return self


def derivation_cycles(claims: tuple[Claim, ...] | list[Claim]) -> list[str]:
    """IDs of claims that sit on a ``derived_from`` cycle (only edges within ``claims``)."""
    deps = {c.id: c.derived_from for c in claims}
    state: dict[str, int] = {}  # 1 = visiting, 2 = done
    on_cycle: set[str] = set()

    def visit(cid: str, path: list[str]) -> None:
        state[cid] = 1
        path.append(cid)
        for d in deps[cid]:
            if d not in deps:
                continue
            if state.get(d) == 1:
                on_cycle.update(path[path.index(d) :])
            elif state.get(d) is None:
                visit(d, path)
        path.pop()
        state[cid] = 2

    for cid in deps:
        if cid not in state:
            visit(cid, [])
    return [cid for cid in deps if cid in on_cycle]
