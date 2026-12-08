"""One SQLite database for the evidence layer (ADR-018).

``Database`` owns a SQLAlchemy engine with foreign keys switched on and every table
created. In-memory URLs share a single connection, so all components see the same data.
Close it (or use it as a context manager) so no connection is left for the garbage
collector.

A database file may be shared by several processes at once (an MCP server and the hook
processes of the same project, ADR-063). So a file database runs in WAL mode (readers
never block the writer), waits up to ``BUSY_TIMEOUT_MS`` for a lock instead of failing,
and starts every transaction with ``BEGIN IMMEDIATE``: a transaction that reads the log's
head and then appends to it holds the write lock from its first read, so two processes
can never both read the same head (with deferred transactions one of them would fail
when it tried to write).
"""

from __future__ import annotations

from types import TracebackType
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.pool import StaticPool

from core.storage.schema import metadata

MEMORY_URL = "sqlite://"
BUSY_TIMEOUT_MS = 15_000


def _enable_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def _file_settings(dbapi_connection: Any, _record: Any) -> None:
    # pysqlite would issue its own deferred BEGIN; SQLAlchemy's "begin" event below does it
    dbapi_connection.isolation_level = None
    cursor = dbapi_connection.cursor()
    cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


def _begin_immediate(conn: Any) -> None:
    conn.exec_driver_sql("BEGIN IMMEDIATE")


def make_engine(url: str = MEMORY_URL) -> Engine:
    if not url.startswith("sqlite"):
        raise ValueError(f"only SQLite is supported, got {url!r}")
    in_memory = url in (MEMORY_URL, "sqlite:///:memory:")
    kwargs: dict[str, Any] = {}
    if in_memory:
        # One shared connection: otherwise every connection would get its own empty DB.
        kwargs = {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
    engine = create_engine(url, **kwargs)
    event.listen(engine, "connect", _enable_foreign_keys)
    if not in_memory:
        event.listen(engine, "connect", _file_settings)
        event.listen(engine, "begin", _begin_immediate)
    metadata.create_all(engine)
    return engine


class Database:
    """The evidence layer's database. ``Database()`` is in memory; pass a file URL to keep it."""

    def __init__(self, url: str = MEMORY_URL) -> None:
        self.url = url
        self.engine = make_engine(url)

    @classmethod
    def at(cls, path: str) -> Database:
        """A database file at ``path`` (created if missing)."""
        return cls(f"sqlite:///{path}")

    def close(self) -> None:
        self.engine.dispose()

    def __enter__(self) -> Database:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
