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


def test_a_file_database_uses_wal_and_waits_for_locks(tmp_path):
    from core.storage.db import BUSY_TIMEOUT_MS

    with Database.at(str(tmp_path / "x.db")) as db, db.engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == BUSY_TIMEOUT_MS
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


_WRITER = """
import sys
from datetime import UTC, datetime
from core.ledger import CaptureStore
from core.storage import Database
from tests.ledger.test_captures import cap

path, who, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
with Database.at(path) as db:
    store = CaptureStore(db, clock=lambda: datetime.now(UTC))
    for i in range(n):
        store.append(cap(f"{who}-{i}", session=who))
"""


def test_two_processes_can_append_to_one_log(tmp_path):
    """The MCP server and the hooks write the same project database at the same time
    (ADR-063): every append must land, in one unbroken chain."""
    import subprocess
    import sys
    from pathlib import Path

    from core.ledger import read_entries, verify_log

    root = Path(__file__).resolve().parents[2]
    path = str(tmp_path / "shared.db")
    Database.at(path).close()  # create the schema once, before the race
    n = 15
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _WRITER, path, who, str(n)],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for who in ("a", "b", "c")
    ]
    for p in procs:
        _, err = p.communicate(timeout=180)
        assert p.returncode == 0, err
    with Database.at(path) as db:
        assert len(read_entries(db)) == 3 * n
        assert verify_log(db).ok
