"""The SQLite database wrapper (core/storage)."""

from __future__ import annotations

import pytest
from sqlalchemy import insert, inspect, text
from sqlalchemy.exc import IntegrityError

from core.storage import MEMORY_URL, Database, make_engine
from core.storage import schema as t


def test_only_sqlite_is_supported():
    with pytest.raises(ValueError, match="only SQLite"):
        make_engine("postgresql://localhost/x")


def test_every_table_is_created():
    with Database() as db:
        names = set(inspect(db.engine).get_table_names())
    assert names == set(t.metadata.tables)


def test_in_memory_database_is_shared_across_connections():
    with Database(MEMORY_URL) as db:
        with db.engine.begin() as conn:
            conn.execute(
                insert(t.raw_contents).values(content_hash="h", media_type="text/plain", text="x")
            )
        with db.engine.connect() as conn:
            assert conn.execute(text("select count(*) from raw_contents")).scalar() == 1


def test_foreign_keys_are_enforced():
    with Database() as db, db.engine.begin() as conn, pytest.raises(IntegrityError):
        conn.execute(insert(t.evidence).values(id="ev_x", source_id="src_missing", json="{}"))


def test_file_database(tmp_path):
    path = tmp_path / "x.db"
    with Database.at(str(path)) as db:
        assert db.url.endswith("x.db")
    assert path.exists()
