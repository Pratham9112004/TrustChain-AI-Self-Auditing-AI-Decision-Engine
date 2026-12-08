"""TextExcerptAdapter: chosen passages of a text document, as evidence with char spans.

The caller decides which passages matter (the lines around a quote, the lines a field
pattern matched, the head of a file) and passes them as character ranges (``line_bounds``
widens a range to whole lines); each becomes one excerpt, trimmed of surrounding blank
space, with locator ``line=N`` or ``lines=A-B``. The adapter is format-only: it knows
lines, not meanings.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from core.contracts import CharSpan, ExtractionMethod
from core.evidence import Excerpt, Extraction, MediaType, RawRecord, make_extraction


def line_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """``[start, end)`` widened to whole lines (without the final line break)."""
    lo = text.rfind("\n", 0, start) + 1
    nl = text.find("\n", max(end - 1, lo))
    hi = len(text) if nl < 0 else nl
    if hi > lo and text[hi - 1] == "\r":
        hi -= 1
    return lo, max(hi, lo)


def trimmed(text: str, start: int, end: int) -> tuple[int, int] | None:
    """``[start, end)`` without surrounding blank space; None if nothing is left."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return (start, end) if end > start else None


class TextExcerptAdapter:
    name = "text-excerpt"
    version = "0.1.0"

    def record(
        self,
        text: str,
        *,
        source_type: str,
        case_id: str | None,
        received_at: datetime,
        issuer: str | None = None,
        uri: str | None = None,
    ) -> RawRecord:
        return RawRecord(
            payload=text,
            media_type=MediaType.TEXT,
            source_type=source_type,
            case_id=case_id,
            issuer=issuer,
            received_at=received_at,
            uri=uri,
        )

    def extract(
        self,
        record: RawRecord,
        ranges: Iterable[tuple[int, int]],
        *,
        extracted_at: datetime,
    ) -> Extraction:
        """One excerpt per range (blank or duplicate ranges are skipped)."""
        if record.media_type is not MediaType.TEXT:
            raise ValueError(f"{self.name}: expects {MediaType.TEXT}, got {record.media_type}")
        text = record.payload
        excerpts: list[Excerpt] = []
        for start, end in ranges:
            if not 0 <= start < end <= len(text):
                raise ValueError(f"{self.name}: range {start}-{end} is outside the text")
            span = trimmed(text, start, end)
            if span is None:
                continue
            first = text.count("\n", 0, span[0]) + 1
            last = text.count("\n", 0, span[1]) + 1
            excerpts.append(
                Excerpt(
                    span=CharSpan(start=span[0], end=span[1]),
                    locator=f"lines={first}-{last}" if last > first else f"line={first}",
                    method=ExtractionMethod.RULE_BASED,
                )
            )
        return make_extraction(
            record, excerpts, adapter=self.name, adapter_version=self.version,
            extracted_at=extracted_at,
        )  # fmt: skip
