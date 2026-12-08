"""The evidence layer: adapters' interface, span checks, the SQL store, source reliability.

Domain-agnostic. Format adapters live in ``plugins/adapters``; priors are YAML in a
plugin directory's ``source_priors/``.
"""

from __future__ import annotations

from core.evidence.adapter import (
    EvidenceAdapter,
    Excerpt,
    Extraction,
    RawContent,
    RawReader,
    RawRecord,
    evidence_id_for,
    extraction_errors,
    make_extraction,
    source_id_for,
)
from core.evidence.integrity import (
    EvidenceIntegrityError,
    check_evidence_against_raw,
    check_extraction,
)
from core.evidence.reliability import (
    DEFAULT_PRIOR,
    RegistryError,
    ResolvedPrior,
    SourceRegistry,
)
from core.evidence.spans import (
    MediaType,
    SpanError,
    describe_span,
    escape_token,
    parse_json,
    resolve_pointer,
    resolve_span,
)
from core.evidence.sql_store import SqlEvidenceStore

__all__ = [
    "DEFAULT_PRIOR",
    "EvidenceAdapter",
    "EvidenceIntegrityError",
    "Excerpt",
    "Extraction",
    "MediaType",
    "RawContent",
    "RawReader",
    "RawRecord",
    "RegistryError",
    "ResolvedPrior",
    "SourceRegistry",
    "SpanError",
    "SqlEvidenceStore",
    "check_evidence_against_raw",
    "check_extraction",
    "describe_span",
    "escape_token",
    "evidence_id_for",
    "extraction_errors",
    "make_extraction",
    "parse_json",
    "resolve_pointer",
    "resolve_span",
    "source_id_for",
]
