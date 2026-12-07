"""Support-answer case files: what a retrieval-augmented agent retrieved, as evidence.

A retriever returns passages from a knowledge base; each passage becomes one source of
type ``kb.<collection>`` (``kb.manual``, ``kb.forum``), read line by line, with the
document ID as its issuer. A product-catalog lookup becomes an ``api.product_catalog``
source. Every passage the agent saw is in the case file, whether or not it cites it, so
the auditor reads what the agent read.

The verification pack (``plugins/verification_packs/support_qa.yaml``) says which field
each excerpt holds.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from core.evidence import Extraction
from plugins.adapters.api_response import ApiResponseAdapter
from plugins.adapters.text_document import TextDocumentAdapter

CATALOG_URL = "https://catalog.example.com/v2/products/{sku}"


@dataclass(frozen=True)
class RetrievedPassage:
    collection: str  # e.g. "manual", "forum"
    doc_id: str
    text: str
    uri: str | None = None


class SupportCaseAdapter:
    name = "support-case"
    version = "1.0.0"

    def __init__(self) -> None:
        self._text = TextDocumentAdapter()
        self._catalog = ApiResponseAdapter("api.product_catalog")

    def extract(
        self,
        *,
        case_id: str,
        received_at: datetime,
        passages: Sequence[RetrievedPassage],
        catalog: Mapping[str, Any] | None = None,
    ) -> tuple[Extraction, ...]:
        """One source per retrieved passage, plus the catalog response if there was one."""
        out = [
            self._text.extract(
                self._text.record(
                    p.text,
                    source_type=f"kb.{p.collection}",
                    case_id=case_id,
                    received_at=received_at,
                    issuer=p.doc_id,
                    uri=p.uri,
                ),
                extracted_at=received_at,
            )
            for p in passages
        ]
        if catalog is not None:
            record = self._catalog.record(
                method="GET",
                url=CATALOG_URL.format(sku=catalog.get("sku", "unknown")),
                status=200,
                body=dict(catalog),
                case_id=case_id,
                received_at=received_at,
            )
            out.append(self._catalog.extract(record, extracted_at=received_at))
        return tuple(out)
