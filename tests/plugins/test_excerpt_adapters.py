"""TextExcerptAdapter (chosen passages, whole lines) and JsonDocumentAdapter (any JSON)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from core.evidence import MediaType
from plugins.adapters import JsonDocumentAdapter, TextExcerptAdapter, line_bounds, trimmed

NOW = datetime(2026, 12, 8, tzinfo=UTC)
TEXT = "first line\r\n  second line  \n\nfourth\n"


def test_line_bounds_and_trimming():
    i = TEXT.index("second")
    assert TEXT[slice(*line_bounds(TEXT, i, i + 3))] == "  second line  "
    j = TEXT.index("first")
    assert TEXT[slice(*line_bounds(TEXT, j, j + 1))] == "first line"  # no \r
    assert TEXT[slice(*trimmed(TEXT, *line_bounds(TEXT, i, i + 3)))] == "second line"
    blank = TEXT.index("\n\n") + 1
    assert trimmed(TEXT, blank, blank + 1) is None


def test_excerpts_are_the_given_ranges_with_line_locators():
    a = TextExcerptAdapter()
    record = a.record(TEXT, source_type="project.file", case_id="C", received_at=NOW, uri="x")
    second = TEXT.index("second")
    ext = a.extract(
        record,
        [
            (0, len(TEXT)),
            (second, second + 11),
            (second, second + 11),
            (TEXT.index("\n\n"), TEXT.index("\n\n") + 2),
        ],
        extracted_at=NOW,
    )
    assert [e.content for e in ext.evidence] == [TEXT.strip(), "second line"]
    assert [e.provenance.locator for e in ext.evidence] == ["lines=1-4", "line=2"]
    with pytest.raises(ValueError, match="outside the text"):
        a.extract(record, [(0, len(TEXT) + 1)], extracted_at=NOW)


def test_the_excerpt_adapter_reads_text_only():
    record = JsonDocumentAdapter("agent.declaration").record({"a": 1}, case_id="C",
                                                               received_at=NOW)  # fmt: skip
    with pytest.raises(ValueError, match="expects"):
        TextExcerptAdapter().extract(record, [], extracted_at=NOW)


def test_json_documents_give_one_evidence_per_leaf():
    a = JsonDocumentAdapter("agent.declaration")
    record = a.record({"n": 2, "kind": "x"}, case_id="C", received_at=NOW, issuer="agent")
    assert record.media_type is MediaType.JSON
    ext = a.extract(record, extracted_at=NOW)
    assert {e.provenance.span.pointer: e.content for e in ext.evidence} == {
        "/n": "2",
        "/kind": '"x"',
    }
    other = JsonDocumentAdapter("other").record({"n": 1}, case_id="C", received_at=NOW)
    with pytest.raises(ValueError, match="expects source type"):
        a.extract(other, extracted_at=NOW)
