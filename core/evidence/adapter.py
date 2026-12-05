"""Evidence adapters: raw records in, normalised Sources and Evidence out (ADR-015).

An adapter turns one raw record (a document, a tool output, a DB row, an API response)
into an ``Extraction``: one ``Source`` for the record as received, plus ``Evidence``
excerpts, each with full provenance. Provenance covers source ID, timestamps, content
hashes, extraction method and extractor version, and a span that can be re-read.

The core defines only the interface and the rules every extraction must satisfy. The
format adapters themselves are plugins (``plugins/adapters``), and they contain no
domain logic either.

IDs are content-derived (``make_id``), so ingesting the same record twice yields the
same IDs, and replays line up (principle 6).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any, Protocol

from pydantic import AwareDatetime, Field, model_validator

from core.contracts import (
    Evidence,
    ExtractionMethod,
    IdPrefix,
    Provenance,
    Source,
    canonical_json,
    content_hash,
    make_id,
)
from core.contracts.common import CaseId, Contract, NonEmptyText, Slug, Version
from core.contracts.evidence import Span
from core.evidence.spans import MediaType, SpanError, parse_json, resolve_span


class RawRecord(Contract):
    """A record exactly as received. ``payload`` is the raw text, hashed as is."""

    payload: str = Field(min_length=1)
    media_type: MediaType
    source_type: Slug
    case_id: CaseId | None
    issuer: str | None = None
    received_at: AwareDatetime
    as_of: AwareDatetime | None = None
    uri: str | None = None

    @model_validator(mode="after")
    def _payload_matches_media_type(self) -> RawRecord:
        if self.media_type is MediaType.JSON:
            try:
                parse_json(self.payload)
            except ValueError as exc:
                raise ValueError(f"payload is not valid JSON: {exc}") from exc
        return self

    @classmethod
    def from_json(cls, data: Any, **fields: Any) -> RawRecord:
        """A JSON record from a Python value (serialised canonically, so hashes are stable)."""
        return cls(payload=canonical_json(data), media_type=MediaType.JSON, **fields)

    @property
    def content_hash(self) -> str:
        return content_hash(self.payload)


class RawContent(Contract):
    """Raw source text as kept by a store, for re-reading spans later."""

    media_type: MediaType
    text: str


class RawReader(Protocol):
    """Anything that can hand back a source's raw content (both evidence stores can)."""

    def get_raw(self, source_id: str) -> RawContent | None: ...


class Excerpt(Contract):
    """What an adapter found: where it is, how to describe it, how it was extracted."""

    span: Span
    locator: NonEmptyText
    method: ExtractionMethod


def source_id_for(record: RawRecord) -> str:
    return make_id(IdPrefix.SOURCE, record.case_id, record.source_type, record.content_hash)


def evidence_id_for(source_id: str, span: Span, extractor: str, extractor_version: str) -> str:
    return make_id(
        IdPrefix.EVIDENCE, source_id, span.model_dump(mode="json"), extractor, extractor_version
    )


def extraction_errors(
    source: Source, raw: RawContent, evidence: Sequence[Evidence], *, require_span: bool = True
) -> list[str]:
    """Every way the extraction fails to match its raw source (empty list = consistent)."""
    errors: list[str] = []
    if content_hash(raw.text) != source.content_hash:
        errors.append(f"source {source.id}: content_hash does not match the raw content")
    seen: set[str] = set()
    for ev in evidence:
        if ev.id in seen:
            errors.append(f"evidence {ev.id} appears twice")
        seen.add(ev.id)
        if ev.provenance.source_id != source.id:
            errors.append(f"evidence {ev.id} points at {ev.provenance.source_id}, not {source.id}")
            continue
        span = ev.provenance.span
        if span is None:
            if require_span:
                errors.append(f"evidence {ev.id} has no span, so it cannot be re-read")
            continue
        try:
            excerpt = resolve_span(raw.text, raw.media_type, span)
        except SpanError as exc:
            errors.append(f"evidence {ev.id}: {exc}")
            continue
        if excerpt != ev.content:
            errors.append(f"evidence {ev.id}: its span reads {excerpt!r}, not {ev.content!r}")
    return errors


class Extraction(Contract):
    """One raw record, normalised: its Source, its raw content, and its Evidence."""

    source: Source
    raw: RawContent
    evidence: tuple[Evidence, ...]
    adapter: Slug
    adapter_version: Version

    @model_validator(mode="after")
    def _consistent(self) -> Extraction:
        errors = extraction_errors(self.source, self.raw, self.evidence)
        if errors:
            raise ValueError("inconsistent extraction:\n  - " + "\n  - ".join(errors))
        return self

    def by_pointer(self, pointer: str) -> Evidence:
        """The evidence item at a JSON pointer (convenience for callers and demos)."""
        for ev in self.evidence:
            span = ev.provenance.span
            if span is not None and getattr(span, "pointer", None) == pointer:
                return ev
        raise KeyError(f"no evidence at JSON pointer {pointer!r} in {self.source.id}")

    def by_content(self, text: str) -> Evidence:
        """The first evidence item whose excerpt contains ``text``."""
        for ev in self.evidence:
            if text in ev.content:
                return ev
        raise KeyError(f"no evidence containing {text!r} in {self.source.id}")


def make_extraction(
    record: RawRecord,
    excerpts: Iterable[Excerpt],
    *,
    adapter: str,
    adapter_version: str,
    extracted_at: datetime,
) -> Extraction:
    """Build a checked Extraction from what an adapter found. Shared by all adapters."""
    source = Source(
        id=source_id_for(record),
        source_type=record.source_type,
        case_id=record.case_id,
        issuer=record.issuer,
        received_at=record.received_at,
        as_of=record.as_of,
        content_hash=record.content_hash,
        uri=record.uri,
    )
    evidence: dict[str, Evidence] = {}
    for ex in excerpts:
        text = resolve_span(record.payload, record.media_type, ex.span)
        eid = evidence_id_for(source.id, ex.span, adapter, adapter_version)
        evidence.setdefault(
            eid,
            Evidence(
                id=eid,
                content=text,
                content_hash=content_hash(text),
                provenance=Provenance(
                    source_id=source.id,
                    locator=ex.locator,
                    span=ex.span,
                    extraction_method=ex.method,
                    extractor=adapter,
                    extractor_version=adapter_version,
                    extracted_at=extracted_at,
                ),
            ),
        )
    if not evidence:
        raise ValueError(f"{adapter}: found no evidence in the {record.source_type} record")
    return Extraction(
        source=source,
        raw=RawContent(media_type=record.media_type, text=record.payload),
        evidence=tuple(evidence.values()),
        adapter=adapter,
        adapter_version=adapter_version,
    )


class EvidenceAdapter(Protocol):
    """Turns one raw record into an Extraction. ``extracted_at`` is injected for replay.

    ``version`` must change whenever the adapter's code *or configuration* would extract
    something different, because it goes into every evidence ID and provenance record.
    """

    @property
    def name(self) -> str: ...

    @property
    def version(self) -> str: ...

    def extract(self, record: RawRecord, *, extracted_at: datetime) -> Extraction: ...
