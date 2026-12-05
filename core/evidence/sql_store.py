"""SqlEvidenceStore: the case-scoped evidence store, persisted in SQLite (ADR-015, ADR-018).

It implements the same ``EvidenceStore`` protocol as the in-memory store, so the
auditor's reference resolution works unchanged, and it adds what lineage needs: the
**raw content** of each source.

Integrity rules on write (same as the in-memory store):

- an extraction is refused unless the raw content hashes to ``Source.content_hash`` and
  every span re-reads to exactly its evidence excerpt;
- evidence needs its source first; if the source's raw content is stored, a span on the
  evidence is re-read and must match;
- re-adding an identical record does nothing; reusing an ID for different content is an
  error. ``ingest`` runs in one transaction, so a refused extraction leaves no trace.
"""

from __future__ import annotations

from sqlalchemy import Connection, insert, select

from core.contracts import Evidence, Source
from core.evidence.adapter import Extraction, RawContent
from core.evidence.integrity import (
    EvidenceIntegrityError,
    check_evidence_against_raw,
    check_extraction,
)
from core.storage import Database
from core.storage import schema as t


def _visible(source: Source, case_id: str) -> bool:
    return source.case_id is None or source.case_id == case_id


class SqlEvidenceStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    # ------------------------------------------------------------------ writes

    def ingest(self, extraction: Extraction) -> None:
        """Store one extraction (raw content, source, evidence) atomically."""
        check_extraction(extraction)
        with self._db.engine.begin() as conn:
            self._put_raw(conn, extraction.source.content_hash, extraction.raw)
            self._put_source(conn, extraction.source)
            for ev in extraction.evidence:
                self._put_evidence(conn, ev)

    def add_source(self, source: Source) -> None:
        with self._db.engine.begin() as conn:
            self._put_source(conn, source)

    def add_evidence(self, evidence: Evidence) -> None:
        with self._db.engine.begin() as conn:
            self._put_evidence(conn, evidence)

    def _put_raw(self, conn: Connection, content_hash: str, raw: RawContent) -> None:
        row = conn.execute(
            select(t.raw_contents).where(t.raw_contents.c.content_hash == content_hash)
        ).first()
        if row is not None:
            if row.text != raw.text or row.media_type != raw.media_type:
                raise EvidenceIntegrityError(
                    f"raw content {content_hash} already stored differently"
                )
            return
        conn.execute(
            insert(t.raw_contents).values(
                content_hash=content_hash, media_type=raw.media_type.value, text=raw.text
            )
        )

    def _put_source(self, conn: Connection, source: Source) -> None:
        existing = self._source(conn, source.id)
        if existing is not None:
            if existing != source:
                raise EvidenceIntegrityError(
                    f"source {source.id} already exists with different content"
                )
            return
        conn.execute(
            insert(t.sources).values(
                id=source.id,
                case_id=source.case_id,
                content_hash=source.content_hash,
                json=source.model_dump_json(),
            )
        )

    def _put_evidence(self, conn: Connection, evidence: Evidence) -> None:
        source = self._source(conn, evidence.provenance.source_id)
        if source is None:
            raise EvidenceIntegrityError(
                f"evidence {evidence.id}: unknown source {evidence.provenance.source_id}; "
                "add the source first"
            )
        check_evidence_against_raw(evidence, source, self._raw(conn, source))
        row = conn.execute(select(t.evidence.c.json).where(t.evidence.c.id == evidence.id)).first()
        if row is not None:
            if Evidence.model_validate_json(row.json) != evidence:
                raise EvidenceIntegrityError(
                    f"evidence {evidence.id} already exists with different content"
                )
            return
        conn.execute(
            insert(t.evidence).values(
                id=evidence.id, source_id=source.id, json=evidence.model_dump_json()
            )
        )

    # ------------------------------------------------------------------ reads

    @staticmethod
    def _source(conn: Connection, source_id: str) -> Source | None:
        row = conn.execute(select(t.sources.c.json).where(t.sources.c.id == source_id)).first()
        return Source.model_validate_json(row.json) if row is not None else None

    @staticmethod
    def _raw(conn: Connection, source: Source) -> RawContent | None:
        row = conn.execute(
            select(t.raw_contents).where(t.raw_contents.c.content_hash == source.content_hash)
        ).first()
        return RawContent(media_type=row.media_type, text=row.text) if row is not None else None

    def get_source(self, source_id: str, case_id: str) -> Source | None:
        with self._db.engine.connect() as conn:
            source = self._source(conn, source_id)
        return source if source is not None and _visible(source, case_id) else None

    def get_evidence(self, evidence_id: str, case_id: str) -> Evidence | None:
        with self._db.engine.connect() as conn:
            row = conn.execute(
                select(t.evidence.c.json, t.sources.c.json.label("source_json"))
                .join(t.sources, t.sources.c.id == t.evidence.c.source_id)
                .where(t.evidence.c.id == evidence_id)
            ).first()
        if row is None:
            return None
        source = Source.model_validate_json(row.source_json)
        return Evidence.model_validate_json(row.json) if _visible(source, case_id) else None

    def list_evidence(self, case_id: str) -> tuple[Evidence, ...]:
        """Every evidence item whose source belongs to ``case_id``, sorted by ID."""
        with self._db.engine.connect() as conn:
            rows = conn.execute(
                select(t.evidence.c.json)
                .join(t.sources, t.sources.c.id == t.evidence.c.source_id)
                .where(t.sources.c.case_id == case_id)
                .order_by(t.evidence.c.id)
            ).all()
        return tuple(Evidence.model_validate_json(r.json) for r in rows)

    def get_raw(self, source_id: str) -> RawContent | None:
        """The raw content of a source, if the store holds it (not case-scoped: for lineage)."""
        with self._db.engine.connect() as conn:
            source = self._source(conn, source_id)
            return self._raw(conn, source) if source is not None else None
