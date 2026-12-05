"""Integrity rules every evidence store applies on write (ADR-015).

Stores never trust the objects they are handed: they re-run the extraction checks and
re-read spans against the raw content they hold.
"""

from __future__ import annotations

from core.contracts import Evidence, Source
from core.evidence.adapter import Extraction, RawContent, extraction_errors


class EvidenceIntegrityError(ValueError):
    """A record that does not match its raw source or an existing record."""


def check_extraction(extraction: Extraction) -> None:
    """Re-run every extraction check (the store never trusts the caller's object)."""
    errors = extraction_errors(extraction.source, extraction.raw, extraction.evidence)
    if errors:
        raise EvidenceIntegrityError("refused extraction:\n  - " + "\n  - ".join(errors))


def check_evidence_against_raw(evidence: Evidence, source: Source, raw: RawContent | None) -> None:
    """If the raw content is known, a span on ``evidence`` must re-read to its excerpt."""
    if raw is None or evidence.provenance.span is None:
        return
    errors = extraction_errors(source, raw, (evidence,), require_span=False)
    if errors:
        raise EvidenceIntegrityError(errors[0])
