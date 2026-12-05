"""DbRowAdapter: one row of a database table, as evidence (one item per column).

The source type is ``db.<table>``. Each excerpt's locator names the table and the row's
primary key, so the row can be found again in the original database.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from core.evidence import RawRecord
from plugins.adapters._structured import StructuredAdapter

_SCALAR = (str, int, float, bool)


class DbRowAdapter(StructuredAdapter):
    name = "db-row"
    version = "0.1.0"

    def __init__(self, table: str, pk_columns: Sequence[str]) -> None:
        if not pk_columns:
            raise ValueError("a DB row adapter needs at least one primary-key column")
        self.table = table
        self.pk_columns = tuple(pk_columns)
        self.source_type = f"db.{table}"

    def expected_source_type(self) -> str:
        return self.source_type

    def check_document(self, document: Any) -> None:
        if not isinstance(document, dict):
            raise ValueError(f"{self.name}: a row must be a JSON object")
        missing = [c for c in self.pk_columns if c not in document]
        if missing:
            raise ValueError(f"{self.name}: row has no primary-key column(s) {missing}")
        bad = [c for c in self.pk_columns if not isinstance(document[c], _SCALAR)]
        if bad:
            raise ValueError(f"{self.name}: primary-key column(s) {bad} must be scalar")

    def primary_key(self, row: Mapping[str, Any]) -> str:
        return ",".join(f"{c}={row[c]}" for c in self.pk_columns)

    def locator_prefix(self, document: Any) -> str:
        return f"table={self.table};pk={self.primary_key(document)};"

    def record(
        self,
        row: Mapping[str, Any],
        *,
        case_id: str | None,
        received_at: datetime,
        issuer: str | None = None,
        as_of: datetime | None = None,
    ) -> RawRecord:
        """Wrap a row (already read from the database) as a raw record."""
        self.check_document(dict(row))
        return RawRecord.from_json(
            dict(row),
            source_type=self.source_type,
            case_id=case_id,
            issuer=issuer,
            received_at=received_at,
            as_of=as_of,
            uri=f"db://{self.table}/{self.primary_key(row)}",
        )
