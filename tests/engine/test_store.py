"""InMemoryEvidenceStore: case scoping, shared records, insert integrity."""

from __future__ import annotations

import pytest

from core.engine import InMemoryEvidenceStore
from tests.engine.builders import evidence, source, standard_store


def test_records_resolve_in_their_own_case():
    s = standard_store()
    assert s.get_source("src_1", "C-1") == source("src_1")
    assert s.get_evidence("ev_1", "C-1") == evidence("ev_1")


def test_records_of_another_case_do_not_resolve():
    s = standard_store()
    assert s.get_source("src_other", "C-1") is None
    assert s.get_evidence("ev_other", "C-1") is None
    assert s.get_evidence("ev_other", "C-2") is not None


def test_shared_records_resolve_in_every_case():
    s = standard_store()
    for case in ("C-1", "C-2", "anything"):
        assert s.get_source("src_shared", case) is not None
        assert s.get_evidence("ev_shared", case) is not None


def test_unknown_ids_do_not_resolve():
    s = standard_store()
    assert s.get_source("src_nope", "C-1") is None
    assert s.get_evidence("ev_nope", "C-1") is None


def test_constructor_accepts_records():
    s = InMemoryEvidenceStore([source("src_1")], [evidence("ev_1")])
    assert s.get_evidence("ev_1", "C-1") is not None


def test_evidence_needs_its_source_first():
    with pytest.raises(ValueError, match="unknown source src_1"):
        InMemoryEvidenceStore().add_evidence(evidence("ev_1"))


def test_re_adding_identical_records_is_a_no_op():
    s = standard_store()
    s.add_source(source("src_1"))
    s.add_evidence(evidence("ev_1"))
    assert s.get_evidence("ev_1", "C-1") == evidence("ev_1")


def test_reusing_an_id_for_different_content_is_rejected():
    s = standard_store()
    with pytest.raises(ValueError, match="source src_1 already exists"):
        s.add_source(source("src_1", case_id="C-9"))
    with pytest.raises(ValueError, match="evidence ev_1 already exists"):
        s.add_evidence(evidence("ev_1", content="amount: 11"))
