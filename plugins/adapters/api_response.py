"""ApiResponseAdapter: an HTTP API response, as evidence. It makes no network calls.

The caller fetches the response; the adapter records it as an envelope
``{"request": {"method", "url"}, "status", "body"}``, so the status code is evidence
too (a 404 says something). The body must be JSON; plain-text bodies go through
``TextDocumentAdapter`` instead.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from core.evidence import RawRecord, parse_json
from plugins.adapters._structured import StructuredAdapter

_ENVELOPE_KEYS = {"request", "status", "body"}


class ApiResponseAdapter(StructuredAdapter):
    name = "api-response"
    version = "0.1.0"

    def __init__(self, source_type: str) -> None:
        self.source_type = source_type

    def expected_source_type(self) -> str:
        return self.source_type

    def check_document(self, document: Any) -> None:
        if not isinstance(document, dict) or set(document) != _ENVELOPE_KEYS:
            raise ValueError(
                f"{self.name}: expected an envelope with keys {sorted(_ENVELOPE_KEYS)}"
            )
        request = document["request"]
        if not isinstance(request, dict) or set(request) != {"method", "url"}:
            raise ValueError(f"{self.name}: request must have exactly 'method' and 'url'")
        status = document["status"]
        if not isinstance(status, int) or isinstance(status, bool) or not 100 <= status <= 599:
            raise ValueError(f"{self.name}: status must be an HTTP status code, got {status!r}")

    def locator_prefix(self, document: Any) -> str:
        request = document["request"]
        return f"{request['method']} {request['url']};"

    def record(
        self,
        *,
        method: str,
        url: str,
        status: int,
        body: str | Any,
        case_id: str | None,
        received_at: datetime,
        issuer: str | None = None,
        as_of: datetime | None = None,
    ) -> RawRecord:
        """Wrap a response (already fetched) as a raw record. ``body`` is JSON text or a value."""
        parsed = body
        if isinstance(body, str):
            try:
                parsed = parse_json(body)
            except ValueError as exc:
                raise ValueError(f"{self.name}: body is not valid JSON: {exc}") from exc
        envelope = {
            "request": {"method": method.upper(), "url": url},
            "status": status,
            "body": parsed,
        }
        self.check_document(envelope)
        return RawRecord.from_json(
            envelope,
            source_type=self.source_type,
            case_id=case_id,
            issuer=issuer,
            received_at=received_at,
            as_of=as_of,
            uri=url,
        )
