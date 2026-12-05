"""One SQLite database for the evidence layer (ADR-018).

``Database`` owns a SQLAlchemy engine with foreign keys switched on and every table
created. In-memory URLs share a single connection, so all components see the same data.
Close it (or use it as a context manager) so no connection is left for the garbage
collector.
"""

from __future__ import annotations

from types import TracebackType
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.pool import StaticPool

from core.storage.schema import metadata

MEMORY_URL = "sqlite://"


def _enable_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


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
