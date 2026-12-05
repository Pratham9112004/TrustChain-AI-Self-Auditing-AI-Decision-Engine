"""One conformance suite for both evidence stores (in-memory and SQLite).

Whatever the backend, the auditor must see the same case-scoped records, and every
store must refuse the same integrity violations.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from core.contracts import Evidence, content_hash
from core.engine import InMemoryEvidenceStore
from core.evidence import (
    EvidenceIntegrityError,
    Extraction,
    RawContent,
    SqlEvidenceStore,
    make_extraction,
)
from core.storage import Database
from tests.engine.builders import claim, evidence, pipeline, proposal, source
from tests.evidence.builders import (
    CASE,
    T0,
    TEXT,
    char,
    json_extraction,
    json_record,
    pointer,
    text_extraction,
    text_record,
)


@pytest.fixture(params=["memory", "sql"])
def store(request) -> Iterator[InMemoryEvidenceStore | SqlEvidenceStore]:
    if request.param == "memory":
        yield InMemoryEvidenceStore()
    else:
        with Database() as db:
            yield SqlEvidenceStore(db)


def _forged(x: Extraction, **raw_changes) -> Extraction:
    """An Extraction that skipped validation: stores must re-check, never trust."""
    return Extraction.model_construct(
        source=x.source,
        raw=x.raw.model_copy(update=raw_changes),
        evidence=x.evidence,
        adapter=x.adapter,
        adapter_version=x.adapter_version,
    )


def test_list_evidence_is_exactly_the_case_file(store):
    mine = text_extraction()
    mine_json = json_extraction()
    other = text_extraction("Other\nTotal: 412.50 EUR\n", case_id="C-2")
    shared = json_extraction({"amount": 1, "items": [{"name": "a"}, {"name": "b"}]}, case_id=None)
    for x in (mine, mine_json, other, shared):
        store.ingest(x)
    expected = sorted((*mine.evidence, *mine_json.evidence), key=lambda e: e.id)
    assert store.list_evidence(CASE) == tuple(expected)
    assert store.list_evidence("C-2") == other.evidence
    assert store.list_evidence("C-404") == ()


def test_ingest_then_resolve_in_case(store):
    x = text_extraction()
    store.ingest(x)
    assert store.get_source(x.source.id, CASE) == x.source
    assert store.get_evidence(x.evidence[0].id, CASE) == x.evidence[0]
    assert store.get_raw(x.source.id) == x.raw


def test_records_of_another_case_do_not_resolve(store):
    x = text_extraction(case_id="C-2")
    store.ingest(x)
    assert store.get_source(x.source.id, CASE) is None
    assert store.get_evidence(x.evidence[0].id, CASE) is None
    assert store.get_evidence(x.evidence[0].id, "C-2") is not None


def test_shared_records_resolve_everywhere(store):
    x = json_extraction(case_id=None)
    store.ingest(x)
    for case in ("C-1", "C-2"):
        assert store.get_evidence(x.evidence[0].id, case) == x.evidence[0]


def test_unknown_ids_do_not_resolve(store):
    assert store.get_source("src_nope", CASE) is None
    assert store.get_evidence("ev_nope", CASE) is None
    assert store.get_raw("src_nope") is None


def test_re_ingest_is_a_no_op(store):
    x = json_extraction()
    store.ingest(x)
    store.ingest(x)
    assert store.get_raw(x.source.id) == x.raw


def test_ingest_refuses_raw_that_does_not_hash_to_the_source(store):
    x = text_extraction()
    with pytest.raises(EvidenceIntegrityError, match="does not match the raw content"):
        store.ingest(_forged(x, text=TEXT + "!"))
    assert store.get_source(x.source.id, CASE) is None  # nothing was written


def test_ingest_refuses_a_span_mismatch(store):
    x = text_extraction()
    ev = x.evidence[0]
    forged_ev = Evidence.model_construct(
        id=ev.id,
        content="Total: 1.00 EUR",
        content_hash=content_hash("x"),
        provenance=ev.provenance,
    )
    forged = Extraction.model_construct(
        source=x.source, raw=x.raw, evidence=(forged_ev,), adapter="a", adapter_version="1"
    )
    with pytest.raises(EvidenceIntegrityError, match="its span reads"):
        store.ingest(forged)
    assert store.get_evidence(ev.id, CASE) is None


def test_ingest_is_all_or_nothing(store):
    """A conflict on the last evidence item leaves no raw content, source or evidence."""
    x = json_extraction()
    clash = x.evidence[1]
    store.add_source(x.source)
    store.add_evidence(
        clash.model_copy(
            update={"provenance": clash.provenance.model_copy(update={"locator": "other"})}
        )
    )
    with pytest.raises(EvidenceIntegrityError, match="already exists with different content"):
        store.ingest(x)
    assert store.get_evidence(x.evidence[0].id, CASE) is None
    assert store.get_raw(x.source.id) is None


def test_same_raw_bytes_under_another_media_type_are_refused(store):
    """Raw content is keyed by hash; the same bytes cannot be text in one place, JSON in another."""
    payload = '{"a":1}'
    as_text = make_extraction(
        text_record(payload),
        [char(0, len(payload))],
        adapter="a",
        adapter_version="1",
        extracted_at=T0,
    )
    as_json = make_extraction(
        json_record({"a": 1}, case_id="C-2"),
        [pointer("/a")],
        adapter="a",
        adapter_version="1",
        extracted_at=T0,
    )
    assert as_text.source.content_hash == as_json.source.content_hash
    store.ingest(as_text)
    with pytest.raises(EvidenceIntegrityError, match="already stored differently"):
        store.ingest(as_json)


def test_evidence_needs_its_source_first(store):
    with pytest.raises(EvidenceIntegrityError, match="unknown source src_1"):
        store.add_evidence(evidence("ev_1"))


def test_reusing_an_id_for_different_content_is_refused(store):
    store.add_source(source("src_1"))
    store.add_evidence(evidence("ev_1"))
    store.add_source(source("src_1"))  # identical: no-op
    store.add_evidence(evidence("ev_1"))
    with pytest.raises(EvidenceIntegrityError, match="source src_1 already exists"):
        store.add_source(source("src_1", case_id="C-9"))
    with pytest.raises(EvidenceIntegrityError, match="evidence ev_1 already exists"):
        store.add_evidence(evidence("ev_1", content="amount: 11"))


def test_hand_added_evidence_with_a_span_is_re_read_when_raw_is_known(store):
    x = text_extraction()
    store.ingest(x)
    ev = x.evidence[0]
    wrong = Evidence(
        id="ev_hand",
        content="Hotel!",
        content_hash=content_hash("Hotel!"),
        provenance=ev.provenance,
    )
    with pytest.raises(EvidenceIntegrityError, match="its span reads"):
        store.add_evidence(wrong)


def test_hand_added_records_have_no_raw(store):
    store.add_source(source("src_1"))
    assert store.get_raw("src_1") is None


def test_raw_content_is_returned_with_its_media_type(store):
    x = json_extraction()
    store.ingest(x)
    assert store.get_raw(x.source.id) == RawContent(media_type="application/json", text=x.raw.text)


def test_audits_over_both_backends_are_identical():
    """The auditor cannot tell the stores apart: same proposal -> same replay view."""
    x = text_extraction()
    p = proposal([claim("clm_total", x.evidence[0].id)], extra_refs=["ev_ghost"])
    memory = InMemoryEvidenceStore()
    memory.ingest(x)
    with Database() as db:
        sql = SqlEvidenceStore(db)
        sql.ingest(x)
        a = pipeline(memory).audit(p).trace.replay_view()
        b = pipeline(sql).audit(p).trace.replay_view()
    assert a == b
    assert a["unresolved_refs"] == ["ev_ghost"]
    assert [e["id"] for e in a["evidence"]] == [x.evidence[0].id]
