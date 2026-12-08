"""The four format adapters (plugins/adapters): determinism, spans, provenance, refusals."""

from __future__ import annotations

import pytest

from core.contracts import CharSpan, ExtractionMethod, JsonPointerSpan, content_hash
from core.evidence import Extraction, MediaType, RawRecord, extraction_errors, resolve_span
from plugins.adapters import (
    ApiResponseAdapter,
    DbRowAdapter,
    TextDocumentAdapter,
    ToolOutputAdapter,
)
from plugins.adapters._structured import json_leaves
from tests.evidence.builders import T0, json_record, text_record

RECEIPT = "Example Hotel\n\n  Total:  412.50 EUR  \r\nTotal: 10.00 EUR\nPaid ✓\n"


def assert_rereadable(x: Extraction) -> None:
    """Every excerpt re-reads from the raw payload, with full provenance."""
    assert extraction_errors(x.source, x.raw, x.evidence) == []
    for ev in x.evidence:
        assert resolve_span(x.raw.text, x.raw.media_type, ev.provenance.span) == ev.content
        assert ev.content_hash == content_hash(ev.content)
        assert ev.provenance.extractor == x.adapter
        assert ev.provenance.extractor_version == x.adapter_version
        assert ev.provenance.extracted_at == T0


# ---------------------------------------------------------------- text documents


def test_text_lines_mode_trims_and_skips_blank_lines():
    adapter = TextDocumentAdapter()
    x = adapter.extract(text_record(RECEIPT), extracted_at=T0)
    assert [e.content for e in x.evidence] == [
        "Example Hotel",
        "Total:  412.50 EUR",
        "Total: 10.00 EUR",
        "Paid ✓",
    ]
    assert [e.provenance.locator for e in x.evidence] == ["line=1", "line=3", "line=4", "line=5"]
    assert all(e.provenance.extraction_method is ExtractionMethod.RULE_BASED for e in x.evidence)
    assert all(isinstance(e.provenance.span, CharSpan) for e in x.evidence)
    assert_rereadable(x)


def test_text_patterns_mode_uses_value_group_and_counts_matches():
    adapter = TextDocumentAdapter(
        {"total": r"^\s*Total:\s*(?P<value>[\d.]+ EUR)", "hotel": "Hotel"}
    )
    x = adapter.extract(text_record(RECEIPT), extracted_at=T0)
    assert [(e.content, e.provenance.locator) for e in x.evidence] == [
        ("412.50 EUR", "pattern=total;match=1;line=3"),
        ("10.00 EUR", "pattern=total;match=2;line=4"),
        ("Hotel", "pattern=hotel;match=1;line=1"),
    ]
    assert_rereadable(x)


def test_text_patterns_skip_empty_matches():
    adapter = TextDocumentAdapter({"opt": r"Total:(?P<value>X)?", "empty": r"z*"})
    x = adapter.extract(text_record("Total: 1\nz"), extracted_at=T0)
    assert [e.content for e in x.evidence] == ["z"]


def test_text_patterns_are_part_of_the_version():
    plain = TextDocumentAdapter()
    a = TextDocumentAdapter({"total": "Total"})
    b = TextDocumentAdapter({"total": "Total:"})
    assert plain.version == "0.1.0"
    assert a.version.startswith("0.1.0+")
    assert a.version != b.version
    assert TextDocumentAdapter({"total": "Total"}).version == a.version


def test_text_adapter_refusals():
    with pytest.raises(ValueError, match="snake_case"):
        TextDocumentAdapter({"Bad-Name": "x"})
    with pytest.raises(ValueError, match="expects text/plain"):
        TextDocumentAdapter().extract(json_record(), extracted_at=T0)
    with pytest.raises(ValueError, match="found no evidence"):
        TextDocumentAdapter().extract(text_record("  \n\n"), extracted_at=T0)
    with pytest.raises(ValueError, match="found no evidence"):
        TextDocumentAdapter({"x": "nope"}).extract(text_record("abc"), extracted_at=T0)


def test_text_record_helper():
    record = TextDocumentAdapter().record(
        "abc", source_type="memo", case_id="C-1", received_at=T0, uri="store://x"
    )
    assert record.media_type is MediaType.TEXT
    assert record.uri == "store://x"


def test_same_document_same_ids():
    a = TextDocumentAdapter().extract(text_record(RECEIPT), extracted_at=T0)
    b = TextDocumentAdapter().extract(text_record(RECEIPT), extracted_at=T0)
    assert a == b


# ---------------------------------------------------------------- JSON adapters


def test_json_leaves_in_document_order_with_escaping():
    doc = {"a": {"x/y": 1, "t~": [True, {}]}, "e": [], "n": None}
    assert list(json_leaves(doc)) == ["/a/x~1y", "/a/t~0/0", "/a/t~0/1", "/e", "/n"]
    assert list(json_leaves(5)) == [""]


def test_tool_output_adapter():
    adapter = ToolOutputAdapter("currency.convert")
    record = adapter.record({"rate": 1.08, "pair": ["EUR", "USD"]}, case_id="C-1", received_at=T0)
    assert record.source_type == "tool.currency.convert"
    assert record.issuer == "currency.convert"
    x = adapter.extract(record, extracted_at=T0)
    assert [(e.provenance.locator, e.content) for e in x.evidence] == [
        ("tool=currency.convert;json:/pair/0", '"EUR"'),
        ("tool=currency.convert;json:/pair/1", '"USD"'),
        ("tool=currency.convert;json:/rate", "1.08"),
    ]
    assert all(
        e.provenance.extraction_method is ExtractionMethod.STRUCTURED_FIELD for e in x.evidence
    )
    assert all(isinstance(e.provenance.span, JsonPointerSpan) for e in x.evidence)
    assert_rereadable(x)


def test_scalar_tool_output_is_one_root_excerpt():
    adapter = ToolOutputAdapter("echo")
    x = adapter.extract(adapter.record(42, case_id="C-1", received_at=T0), extracted_at=T0)
    (ev,) = x.evidence
    assert ev.content == "42"
    assert ev.provenance.locator == "tool=echo;json:/"


def test_structured_adapters_refuse_other_records():
    adapter = ToolOutputAdapter("fx")
    with pytest.raises(ValueError, match="expects application/json"):
        adapter.extract(text_record(), extracted_at=T0)
    with pytest.raises(ValueError, match=r"expects source type 'tool.fx'"):
        adapter.extract(json_record(source_type="tool.other"), extracted_at=T0)


def test_db_row_adapter():
    adapter = DbRowAdapter("component_requests", ["tenant", "claim_id"])
    row = {"tenant": "t1", "claim_id": 7, "amount": 412.5, "note": None}
    record = adapter.record(row, case_id="C-1", received_at=T0, issuer="db")
    assert record.uri == "db://component_requests/tenant=t1,claim_id=7"
    assert record.source_type == "db.component_requests"
    x = adapter.extract(record, extracted_at=T0)
    assert x.by_pointer("/amount").provenance.locator == (
        "table=component_requests;pk=tenant=t1,claim_id=7;json:/amount"
    )
    assert x.by_pointer("/note").content == "null"
    assert_rereadable(x)


@pytest.mark.parametrize(
    ("row", "match"),
    [
        ([1, 2], "must be a JSON object"),
        ({"amount": 1}, "no primary-key column"),
        ({"claim_id": [1]}, "must be scalar"),
        ({"claim_id": None}, "must be scalar"),
    ],
)
def test_db_row_adapter_refusals(row, match):
    adapter = DbRowAdapter("component_requests", ["claim_id"])
    with pytest.raises(ValueError, match=match):
        adapter.extract(json_record(row, source_type="db.component_requests"), extracted_at=T0)


def test_db_row_adapter_needs_a_primary_key():
    with pytest.raises(ValueError, match="at least one primary-key column"):
        DbRowAdapter("t", [])


def test_api_response_adapter_records_status_and_request():
    adapter = ApiResponseAdapter("api.approvals")
    record = adapter.record(
        method="get",
        url="https://api.example.com/r/1",
        status=404,
        body='{"error": "not found"}',
        case_id="C-1",
        received_at=T0,
    )
    assert record.uri == "https://api.example.com/r/1"
    x = adapter.extract(record, extracted_at=T0)
    assert x.by_pointer("/status").content == "404"
    assert x.by_pointer("/request/method").content == '"GET"'
    assert x.by_pointer("/body/error").provenance.locator == (
        "GET https://api.example.com/r/1;json:/body/error"
    )
    assert_rereadable(x)


def test_api_response_body_may_be_a_value():
    adapter = ApiResponseAdapter("api.x")
    record = adapter.record(
        method="POST", url="u", status=201, body={"id": 1}, case_id=None, received_at=T0
    )
    assert adapter.extract(record, extracted_at=T0).by_pointer("/body/id").content == "1"


@pytest.mark.parametrize(
    ("doc", "match"),
    [
        ({"status": 200, "body": {}}, "envelope"),
        ({"request": {"method": "GET"}, "status": 200, "body": {}}, "exactly 'method' and 'url'"),
        ({"request": {"method": "GET", "url": "u"}, "status": 99, "body": {}}, "HTTP status"),
        ({"request": {"method": "GET", "url": "u"}, "status": True, "body": {}}, "HTTP status"),
        ({"request": {"method": "GET", "url": "u"}, "status": "200", "body": {}}, "HTTP status"),
    ],
)
def test_api_response_adapter_refusals(doc, match):
    adapter = ApiResponseAdapter("api.x")
    with pytest.raises(ValueError, match=match):
        adapter.extract(json_record(doc, source_type="api.x"), extracted_at=T0)


def test_api_response_body_must_be_json():
    with pytest.raises(ValueError, match="not valid JSON"):
        ApiResponseAdapter("api.x").record(
            method="GET", url="u", status=200, body="<html>", case_id=None, received_at=T0
        )


def test_records_built_by_hand_work_too():
    record = RawRecord(
        payload='{"b": 2,  "a": 1}',  # not canonical: kept and hashed as received
        media_type=MediaType.JSON,
        source_type="tool.x",
        case_id="C-1",
        received_at=T0,
    )
    x = ToolOutputAdapter("x").extract(record, extracted_at=T0)
    assert x.raw.text == '{"b": 2,  "a": 1}'
    assert x.source.content_hash == content_hash('{"b": 2,  "a": 1}')
    assert_rereadable(x)


def test_structured_adapter_defaults():
    """A minimal subclass: any source type, any document shape, no locator prefix."""
    from plugins.adapters._structured import StructuredAdapter

    class Plain(StructuredAdapter):
        name = "plain-json"
        version = "1.0.0"

    x = Plain().extract(json_record({"a": 1}, source_type="anything"), extracted_at=T0)
    assert [e.provenance.locator for e in x.evidence] == ["json:/a"]
