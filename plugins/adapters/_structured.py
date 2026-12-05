"""Shared base for JSON adapters: one evidence item per leaf, addressed by JSON Pointer.

Every leaf of the document (a scalar, an empty object or an empty array) becomes one
excerpt, in document order, so nothing in the record is silently dropped. The excerpt is
the canonical JSON of the leaf, and the span is its RFC 6901 pointer, so the store can
re-read it from the raw payload.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any

from core.contracts import ExtractionMethod, JsonPointerSpan
from core.evidence import (
    Excerpt,
    Extraction,
    MediaType,
    RawRecord,
    escape_token,
    make_extraction,
    parse_json,
)


def json_leaves(value: Any, pointer: str = "") -> Iterator[str]:
    """Pointers to every leaf of ``value``, in document order."""
    if isinstance(value, dict) and value:
        for key, child in value.items():
            yield from json_leaves(child, f"{pointer}/{escape_token(key)}")
    elif isinstance(value, list) and value:
        for index, child in enumerate(value):
            yield from json_leaves(child, f"{pointer}/{index}")
    else:
        yield pointer


class StructuredAdapter:
    """Base for adapters over JSON records. Subclasses set name/version and the hooks."""

    name: str
    version: str

    def expected_source_type(self) -> str | None:
        """If set, records of any other source type are refused."""
        return None

    def check_document(self, document: Any) -> None:
        """Raise ValueError if the document is not the shape this adapter expects."""

    def locator_prefix(self, document: Any) -> str:
        return ""

    def extract(self, record: RawRecord, *, extracted_at: datetime) -> Extraction:
        if record.media_type is not MediaType.JSON:
            raise ValueError(f"{self.name}: expects {MediaType.JSON}, got {record.media_type}")
        expected = self.expected_source_type()
        if expected is not None and record.source_type != expected:
            raise ValueError(
                f"{self.name}: expects source type {expected!r}, got {record.source_type!r}"
            )
        document = parse_json(record.payload)
        self.check_document(document)
        prefix = self.locator_prefix(document)
        excerpts = [
            Excerpt(
                span=JsonPointerSpan(pointer=pointer),
                locator=f"{prefix}json:{pointer or '/'}",
                method=ExtractionMethod.STRUCTURED_FIELD,
            )
            for pointer in json_leaves(document)
        ]
        return make_extraction(
            record,
            excerpts,
            adapter=self.name,
            adapter_version=self.version,
            extracted_at=extracted_at,
        )
