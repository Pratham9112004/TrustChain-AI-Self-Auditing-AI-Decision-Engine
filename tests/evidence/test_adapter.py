"""RawRecord, make_extraction and the extraction consistency rules (core/evidence/adapter.py)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.contracts import CharSpan, Evidence, IdPrefix, Provenance, content_hash, kind_of
from core.evidence import (
    EvidenceAdapter,
    Extraction,
    MediaType,
    RawContent,
    RawRecord,
    extraction_errors,
    make_extraction,
)
from plugins.adapters import TextDocumentAdapter
from tests.evidence.builders import (
    T0,
    TEXT,
    char,
    json_extraction,
    json_record,
    pointer,
    text_extraction,
    text_record,
)


def test_json_record_must_parse():
    with pytest.raises(ValidationError, match="payload is not valid JSON"):
        RawRecord(
            payload="{oops",
            media_type=MediaType.JSON,
            source_type="record",
            case_id="C-1",
            received_at=T0,
        )


def test_raw_record_is_hashed_as_received():
    record = text_record("  raw  ")
    assert record.content_hash == content_hash("  raw  ")


def test_from_json_is_canonical():
    a = json_record({"b": 1, "a": [1, 2]})
    b = json_record({"a": [1, 2], "b": 1})
    assert a.payload == b.payload == '{"a":[1,2],"b":1}'


def test_extraction_has_provenance_and_content_derived_ids():
    x = text_extraction()
    assert kind_of(x.source.id) is IdPrefix.SOURCE
    assert x.source.content_hash == content_hash(TEXT)
    assert x.raw == RawContent(media_type=MediaType.TEXT, text=TEXT)
    (ev,) = x.evidence
    assert ev.content == "Total: 412.50 EUR"
    assert ev.provenance.span == CharSpan(start=6, end=23)
    assert ev.provenance.extractor == "test-adapter"
    assert ev.provenance.extracted_at == T0
    assert text_extraction() == x  # same input -> same IDs


def test_ids_depend_on_case_content_and_extractor():
    base = text_extraction()
    assert text_extraction(case_id="C-2").source.id != base.source.id
    assert text_extraction(TEXT + "x").source.id != base.source.id
    other = make_extraction(
        text_record(),
        [char(6, 23)],
        adapter="other-adapter",
        adapter_version="1.0.0",
        extracted_at=T0,
    )
    assert other.source.id == base.source.id
    assert other.evidence[0].id != base.evidence[0].id


def test_duplicate_spans_collapse_to_one_evidence_item():
    x = make_extraction(
        text_record(), [char(6, 23), char(6, 23)], adapter="a", adapter_version="1", extracted_at=T0
    )
    assert len(x.evidence) == 1


def test_an_extraction_needs_evidence():
    with pytest.raises(ValueError, match="found no evidence"):
        make_extraction(text_record(), [], adapter="a", adapter_version="1", extracted_at=T0)


def test_json_extraction_uses_canonical_values():
    x = json_extraction()
    assert [e.content for e in x.evidence] == ["412.5", '"tax"']
    assert x.by_pointer("/items/1/name").content == '"tax"'
    with pytest.raises(KeyError, match="no evidence at JSON pointer"):
        x.by_pointer("/currency")


def test_by_content():
    x = text_extraction()
    assert x.by_content("412.50").content == "Total: 412.50 EUR"
    with pytest.raises(KeyError, match="no evidence containing"):
        x.by_content("Hotel")


def _tampered(x: Extraction, **changes) -> dict:
    data = x.model_dump(mode="python")
    for path, value in changes.items():
        target = data
        *head, last = path.split(".")
        for key in head:
            target = target[int(key)] if key.isdigit() else target[key]
        target[last] = value
    return data


def test_extraction_rejects_a_raw_content_that_does_not_hash_to_the_source():
    data = _tampered(text_extraction(), **{"raw.text": TEXT + "edited"})
    with pytest.raises(ValidationError, match="content_hash does not match the raw content"):
        Extraction.model_validate(data)


def test_extraction_rejects_a_span_that_reads_something_else():
    x = text_extraction()
    ev = x.evidence[0]
    forged = Evidence(
        id=ev.id,
        content="Total: 999.00 EUR",
        content_hash=content_hash("Total: 999.00 EUR"),
        provenance=ev.provenance,
    )
    with pytest.raises(ValidationError, match=r"its span reads 'Total: 412.50 EUR'"):
        Extraction(source=x.source, raw=x.raw, evidence=(forged,), adapter="a", adapter_version="1")


def test_extraction_errors_lists_every_problem():
    x = json_extraction()
    good = x.evidence[0]
    no_span = good.model_copy(
        update={
            "id": "ev_nospan",
            "provenance": good.provenance.model_copy(update={"span": None}),
        }
    )
    foreign = good.model_copy(
        update={
            "id": "ev_foreign",
            "provenance": good.provenance.model_copy(update={"source_id": "src_other"}),
        }
    )
    bad_pointer = good.model_copy(
        update={
            "id": "ev_badptr",
            "provenance": good.provenance.model_copy(update={"span": pointer("/nope").span}),
        }
    )
    errors = extraction_errors(x.source, x.raw, (good, good, no_span, foreign, bad_pointer))
    assert len(errors) == 4
    assert "appears twice" in errors[0]
    assert "has no span" in errors[1]
    assert "points at src_other" in errors[2]
    assert "no key 'nope'" in errors[3]
    assert extraction_errors(x.source, x.raw, (no_span,), require_span=False) == []


def test_text_document_adapter_satisfies_the_protocol():
    adapter: EvidenceAdapter = TextDocumentAdapter()
    x = adapter.extract(text_record(), extracted_at=T0)
    assert adapter.name == x.adapter == "text-document"
    assert all(isinstance(e.provenance, Provenance) for e in x.evidence)
