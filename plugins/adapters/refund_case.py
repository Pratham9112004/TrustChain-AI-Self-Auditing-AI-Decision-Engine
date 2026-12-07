"""Refund case files: a refund request's raw records as sources and evidence.

The format adapters know formats; this module knows which records a refund request
comes with and what each is called (its source type):

=================  ==========================  ================
record             format adapter              source type
=================  ==========================  ================
order row          ``DbRowAdapter("orders")``   ``db.orders``
carrier tracking   ``ApiResponseAdapter``       ``api.carrier``
customer's form    ``TextDocumentAdapter``      ``customer_form``
refund history     ``ApiResponseAdapter``       ``api.risk``
=================  ==========================  ================

The verification pack (``plugins/verification_packs/refund.yaml``) then says which
field each excerpt holds.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from core.evidence import Extraction
from plugins.adapters.api_response import ApiResponseAdapter
from plugins.adapters.db_row import DbRowAdapter
from plugins.adapters.text_document import TextDocumentAdapter

CARRIER_URL = "https://carrier.example.com/v1/track/{tracking_id}"
RISK_URL = "https://risk.example.com/v1/customers/{customer_id}/refunds?days=90"


class RefundCaseAdapter:
    name = "refund-case"
    version = "1.0.0"

    def __init__(self) -> None:
        self._orders = DbRowAdapter("orders", ["order_id"])
        self._carrier = ApiResponseAdapter("api.carrier")
        self._text = TextDocumentAdapter()
        self._risk = ApiResponseAdapter("api.risk")

    def extract(
        self,
        *,
        case_id: str,
        received_at: datetime,
        order: Mapping[str, Any],
        carrier: Mapping[str, Any],
        form: str,
        risk: Mapping[str, Any],
    ) -> tuple[Extraction, ...]:
        """Order row, carrier response body, customer's form text, refund-history body."""
        at = {"case_id": case_id, "received_at": received_at}
        records = (
            (self._orders, self._orders.record(dict(order), **at)),
            (
                self._carrier,
                self._carrier.record(
                    method="GET",
                    url=CARRIER_URL.format(tracking_id=carrier.get("tracking_id", "unknown")),
                    status=200,
                    body=dict(carrier),
                    **at,
                ),
            ),
            (self._text, self._text.record(form, source_type="customer_form", **at)),
            (
                self._risk,
                self._risk.record(
                    method="GET",
                    url=RISK_URL.format(customer_id=risk.get("customer_id", "unknown")),
                    status=200,
                    body=dict(risk),
                    **at,
                ),
            ),
        )
        return tuple(a.extract(r, extracted_at=received_at) for a, r in records)
