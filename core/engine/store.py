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


class EvidenceStore(Protocol):
    def get_source(self, source_id: str, case_id: str) -> Source | None:
        """The source if it exists and is visible in ``case_id``, else None."""
        ...

    def get_evidence(self, evidence_id: str, case_id: str) -> Evidence | None:
        """The evidence if it exists and its source is visible in ``case_id``, else None."""
        ...


def _visible(source: Source, case_id: str) -> bool:
    return source.case_id is None or source.case_id == case_id


class InMemoryEvidenceStore:
    """A dict-backed store, enough for the skeleton and for tests.

    Integrity is enforced on insert: evidence must point at a source the store already
    holds, so an excerpt can never be resolved without its provenance. Re-adding an
    identical record does nothing; reusing an ID for different content is an error.
    """

    def __init__(self, sources: Iterable[Source] = (), evidence: Iterable[Evidence] = ()) -> None:
        self._sources: dict[str, Source] = {}
        self._evidence: dict[str, Evidence] = {}
        for s in sources:
            self.add_source(s)
        for e in evidence:
            self.add_evidence(e)

    def add_source(self, source: Source) -> None:
        existing = self._sources.get(source.id)
        if existing is not None and existing != source:
            raise ValueError(f"source {source.id} already exists with different content")
        self._sources[source.id] = source

    def add_evidence(self, evidence: Evidence) -> None:
        if evidence.provenance.source_id not in self._sources:
            raise ValueError(
                f"evidence {evidence.id}: unknown source {evidence.provenance.source_id}; "
                "add the source first"
            )
        existing = self._evidence.get(evidence.id)
        if existing is not None and existing != evidence:
            raise ValueError(f"evidence {evidence.id} already exists with different content")
        self._evidence[evidence.id] = evidence

    def get_source(self, source_id: str, case_id: str) -> Source | None:
        source = self._sources.get(source_id)
        return source if source is not None and _visible(source, case_id) else None

    def get_evidence(self, evidence_id: str, case_id: str) -> Evidence | None:
        evidence = self._evidence.get(evidence_id)
        if evidence is None:
            return None
        source = self._sources[evidence.provenance.source_id]
        return evidence if _visible(source, case_id) else None
