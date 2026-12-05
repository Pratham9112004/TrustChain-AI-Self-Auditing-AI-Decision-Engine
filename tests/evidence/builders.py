"""Builders for evidence-layer tests: raw records, extractions, databases."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from core.contracts import CharSpan, ExtractionMethod, JsonPointerSpan
from core.evidence import Excerpt, Extraction, MediaType, RawRecord, make_extraction

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
CASE = "C-1"
TEXT = "Hotel\nTotal: 412.50 EUR\n"
DOC = {"amount": 412.5, "currency": "EUR", "items": [{"name": "room"}, {"name": "tax"}]}


def text_record(text: str = TEXT, case_id: str | None = CASE, **kw: Any) -> RawRecord:
    return RawRecord(
        payload=text,
        media_type=MediaType.TEXT,
        source_type=kw.pop("source_type", "receipt"),
        case_id=case_id,
        received_at=T0,
        **kw,
    )


def json_record(doc: Any = None, case_id: str | None = CASE, **kw: Any) -> RawRecord:
    return RawRecord.from_json(
        DOC if doc is None else doc,
        source_type=kw.pop("source_type", "record"),
        case_id=case_id,
        received_at=T0,
        **kw,
    )


def char(start: int, end: int, locator: str = "test") -> Excerpt:
    return Excerpt(
        span=CharSpan(start=start, end=end), locator=locator, method=ExtractionMethod.RULE_BASED
    )


def pointer(p: str) -> Excerpt:
    return Excerpt(
        span=JsonPointerSpan(pointer=p),
        locator=f"json:{p}",
        method=ExtractionMethod.STRUCTURED_FIELD,
    )


def text_extraction(text: str = TEXT, case_id: str | None = CASE) -> Extraction:
    """Line 2 of the default text ('Total: 412.50 EUR') as the only evidence."""
    start = text.index("Total")
    return make_extraction(
        text_record(text, case_id),
        [char(start, start + len("Total: 412.50 EUR"))],
        adapter="test-adapter",
        adapter_version="1.0.0",
        extracted_at=T0,
    )


def json_extraction(doc: Any = None, case_id: str | None = CASE) -> Extraction:
    return make_extraction(
        json_record(doc, case_id),
        [pointer("/amount"), pointer("/items/1/name")],
        adapter="test-adapter",
        adapter_version="1.0.0",
        extracted_at=T0,
    )
