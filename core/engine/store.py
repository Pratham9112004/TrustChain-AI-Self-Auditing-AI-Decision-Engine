"""The evidence store the auditor resolves agent references against.

The auditor never takes evidence from the agent. It looks up every ID the agent cites
in a store that neither party can edit (ADR-002). Lookups are **case-scoped**: a record
belonging to another case does not resolve, so an agent cannot borrow another case's
documents. Records with ``case_id=None`` are shared reference data and resolve in every case.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from core.contracts import Evidence, Source
from core.evidence.adapter import Extraction, RawContent
from core.evidence.integrity import (
    EvidenceIntegrityError,
    check_evidence_against_raw,
    check_extraction,
)


class EvidenceStore(Protocol):
    def get_source(self, source_id: str, case_id: str) -> Source | None:
        """The source if it exists and is visible in ``case_id``, else None."""
        ...

    def get_evidence(self, evidence_id: str, case_id: str) -> Evidence | None:
        """The evidence if it exists and its source is visible in ``case_id``, else None."""
        ...

    def list_evidence(self, case_id: str) -> tuple[Evidence, ...]:
        """Every evidence item whose source belongs to ``case_id``, sorted by ID.

        The case file the auditor sweeps for omissions. Shared reference data
        (``case_id=None``) is excluded: it is visible to every case, but it is not part
        of this case's record.
        """
        ...


def _visible(source: Source, case_id: str) -> bool:
    return source.case_id is None or source.case_id == case_id


class InMemoryEvidenceStore:
    """A dict-backed store, enough for the skeleton and for tests.

    Integrity is enforced on insert, by the same rules as ``SqlEvidenceStore``: evidence
    must point at a source the store already holds, so an excerpt can never be resolved
    without its provenance; an extraction must match its raw content. Re-adding an
    identical record does nothing; reusing an ID for different content is an error.
    """

    def __init__(self, sources: Iterable[Source] = (), evidence: Iterable[Evidence] = ()) -> None:
        self._sources: dict[str, Source] = {}
        self._evidence: dict[str, Evidence] = {}
        self._raw: dict[str, RawContent] = {}  # by content hash
        for s in sources:
            self.add_source(s)
        for e in evidence:
            self.add_evidence(e)

    def ingest(self, extraction: Extraction) -> None:
        """Store one extraction; all-or-nothing, like the SQL store's transaction."""
        check_extraction(extraction)
        source, raw = extraction.source, extraction.raw
        known_raw = self._raw.get(source.content_hash)
        if known_raw is not None and known_raw != raw:
            raise EvidenceIntegrityError(
                f"raw content {source.content_hash} already stored differently"
            )
        self._check_source(source)
        for ev in extraction.evidence:
            self._check_evidence(ev, source, raw)
        self._raw[source.content_hash] = raw
        self._sources[source.id] = source
        for ev in extraction.evidence:
            self._evidence[ev.id] = ev

    def add_source(self, source: Source) -> None:
        self._check_source(source)
        self._sources[source.id] = source

    def add_evidence(self, evidence: Evidence) -> None:
        source = self._sources.get(evidence.provenance.source_id)
        if source is None:
            raise EvidenceIntegrityError(
                f"evidence {evidence.id}: unknown source {evidence.provenance.source_id}; "
                "add the source first"
            )
        self._check_evidence(evidence, source, self._raw.get(source.content_hash))
        self._evidence[evidence.id] = evidence

    def _check_source(self, source: Source) -> None:
        existing = self._sources.get(source.id)
        if existing is not None and existing != source:
            raise EvidenceIntegrityError(
                f"source {source.id} already exists with different content"
            )

    def _check_evidence(self, evidence: Evidence, source: Source, raw: RawContent | None) -> None:
        check_evidence_against_raw(evidence, source, raw)
        existing = self._evidence.get(evidence.id)
        if existing is not None and existing != evidence:
            raise EvidenceIntegrityError(
                f"evidence {evidence.id} already exists with different content"
            )

    def get_source(self, source_id: str, case_id: str) -> Source | None:
        source = self._sources.get(source_id)
        return source if source is not None and _visible(source, case_id) else None

    def get_evidence(self, evidence_id: str, case_id: str) -> Evidence | None:
        evidence = self._evidence.get(evidence_id)
        if evidence is None:
            return None
        source = self._sources[evidence.provenance.source_id]
        return evidence if _visible(source, case_id) else None

    def list_evidence(self, case_id: str) -> tuple[Evidence, ...]:
        return tuple(
            ev
            for _, ev in sorted(self._evidence.items())
            if self._sources[ev.provenance.source_id].case_id == case_id
        )

    def get_raw(self, source_id: str) -> RawContent | None:
        """The raw content of a source, if the store holds it (not case-scoped: for lineage)."""
        source = self._sources.get(source_id)
        return self._raw.get(source.content_hash) if source is not None else None
