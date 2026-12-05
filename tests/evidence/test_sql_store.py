"""SQLite-specific behaviour of the evidence store: persistence and tamper detection."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import update

from core.evidence import SqlEvidenceStore
from core.storage import Database
from core.storage import schema as t
from tests.evidence.builders import CASE, json_extraction, text_extraction


def test_records_survive_reopening_the_database_file(tmp_path):
    path = tmp_path / "evidence.db"
    x, y = text_extraction(), json_extraction()
    with Database.at(str(path)) as db:
        store = SqlEvidenceStore(db)
        store.ingest(x)
        store.ingest(y)
    with Database.at(str(path)) as db:
        store = SqlEvidenceStore(db)
        assert store.get_evidence(x.evidence[0].id, CASE) == x.evidence[0]
        assert store.get_raw(y.source.id) == y.raw


def test_a_tampered_evidence_row_fails_to_load():
    """The row's JSON is re-validated, so an edited excerpt no longer matches its hash."""
    x = text_extraction()
    with Database() as db:
        store = SqlEvidenceStore(db)
        store.ingest(x)
        ev = x.evidence[0]
        forged = ev.model_dump_json().replace("412.50", "999.00")
        with db.engine.begin() as conn:
            conn.execute(update(t.evidence).where(t.evidence.c.id == ev.id).values(json=forged))
        with pytest.raises(ValidationError, match="content_hash does not match content"):
            store.get_evidence(ev.id, CASE)


def test_stores_on_one_database_share_records():
    x = text_extraction()
    with Database() as db:
        SqlEvidenceStore(db).ingest(x)
        assert SqlEvidenceStore(db).get_source(x.source.id, CASE) == x.source
