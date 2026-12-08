"""JsonDocumentAdapter: any JSON document of a given source type, one evidence per leaf."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from core.evidence import RawRecord
from plugins.adapters._structured import StructuredAdapter


class JsonDocumentAdapter(StructuredAdapter):
    name = "json-document"
    version = "0.1.0"

    def __init__(self, source_type: str) -> None:
        self.source_type = source_type

    def expected_source_type(self) -> str:
        return self.source_type

    def record(
        self,
        document: Any,
        *,
        case_id: str | None,
        received_at: datetime,
        issuer: str | None = None,
        uri: str | None = None,
    ) -> RawRecord:
        return RawRecord.from_json(
            document,
            source_type=self.source_type,
            case_id=case_id,
            issuer=issuer,
            received_at=received_at,
            uri=uri,
        )
