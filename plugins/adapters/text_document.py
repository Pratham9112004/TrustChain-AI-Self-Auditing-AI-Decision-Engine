"""TextDocumentAdapter: a plain-text document, as evidence with character spans.

Two deterministic modes (extraction method ``rule_based``):

- **lines** (default): every non-blank line, trimmed, is one excerpt; locator ``line=N``.
- **patterns**: named regular expressions; each match is one excerpt, or only its
  ``value`` group if the pattern has one; locator ``pattern=<name>;match=K;line=N``.

The patterns are part of the adapter's ``version`` (a fingerprint is appended), because
different patterns extract different evidence from the same document.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from datetime import datetime

from core.contracts import CharSpan, ExtractionMethod, canonical_json
from core.contracts.hashing import sha256_hex
from core.evidence import Excerpt, Extraction, MediaType, RawRecord, make_extraction

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_BASE_VERSION = "0.1.0"


class TextDocumentAdapter:
    name = "text-document"

    def __init__(self, patterns: Mapping[str, str] | None = None) -> None:
        self.patterns: dict[str, re.Pattern[str]] = {}
        for name, pattern in (patterns or {}).items():
            if not _NAME.match(name):
                raise ValueError(f"pattern name {name!r} must be lowercase snake_case")
            self.patterns[name] = re.compile(pattern, re.MULTILINE)
        self.version = _BASE_VERSION
        if self.patterns:
            fingerprint = sha256_hex(canonical_json(sorted((patterns or {}).items())))[:8]
            self.version = f"{_BASE_VERSION}+{fingerprint}"

    def record(
        self,
        text: str,
        *,
        source_type: str,
        case_id: str | None,
        received_at: datetime,
        issuer: str | None = None,
        as_of: datetime | None = None,
        uri: str | None = None,
    ) -> RawRecord:
        return RawRecord(
            payload=text,
            media_type=MediaType.TEXT,
            source_type=source_type,
            case_id=case_id,
            issuer=issuer,
            received_at=received_at,
            as_of=as_of,
            uri=uri,
        )

    def extract(self, record: RawRecord, *, extracted_at: datetime) -> Extraction:
        if record.media_type is not MediaType.TEXT:
            raise ValueError(f"{self.name}: expects {MediaType.TEXT}, got {record.media_type}")
        text = record.payload
        excerpts = list(self._pattern_excerpts(text) if self.patterns else self._lines(text))
        return make_extraction(
            record,
            excerpts,
            adapter=self.name,
            adapter_version=self.version,
            extracted_at=extracted_at,
        )

    @staticmethod
    def _lines(text: str) -> Iterator[Excerpt]:
        offset = 0
        for number, line in enumerate(text.splitlines(keepends=True), start=1):
            body = line.rstrip("\r\n")
            stripped = body.strip()
            if stripped:
                start = offset + (len(body) - len(body.lstrip()))
                yield Excerpt(
                    span=CharSpan(start=start, end=start + len(stripped)),
                    locator=f"line={number}",
                    method=ExtractionMethod.RULE_BASED,
                )
            offset += len(line)

    def _pattern_excerpts(self, text: str) -> Iterator[Excerpt]:
        for name, pattern in self.patterns.items():
            group = "value" if "value" in pattern.groupindex else 0
            for k, match in enumerate(pattern.finditer(text), start=1):
                start, end = match.span(group)
                if end <= start:
                    continue  # an empty match (or an unmatched optional group) says nothing
                line = text.count("\n", 0, start) + 1
                yield Excerpt(
                    span=CharSpan(start=start, end=end),
                    locator=f"pattern={name};match={k};line={line}",
                    method=ExtractionMethod.RULE_BASED,
                )
