"""How an agent integration reaches the auditor (ADR-014).

The SDK may import only ``core.contracts`` (ADR-001), so it never calls the auditor
engine directly. It talks to an ``Auditor``: anything with
``audit(DecisionProposal) -> AuditedDecision``. There are two transports:

- ``InProcessAuditor`` wraps a callable that the *integrator* provides, for example a
  ``core.engine.AuditPipeline``'s ``audit`` method. The agent code never touches it.
- ``HttpAuditor`` POSTs the proposal to the REST API (``POST /audit``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

import httpx2

from core.contracts import AuditedDecision, DecisionProposal


class Auditor(Protocol):
    def audit(self, proposal: DecisionProposal) -> AuditedDecision: ...


class AuditRequestError(RuntimeError):
    """The auditor service rejected the request or failed."""

    def __init__(self, status_code: int, detail: object) -> None:
        super().__init__(f"auditor returned HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


def _error_detail(response: httpx2.Response) -> object:
    """FastAPI's ``detail`` field if the body has one, else the raw body text."""
    try:
        body = response.json()
    except ValueError:
        return response.text
    return body.get("detail", body) if isinstance(body, dict) else body


class InProcessAuditor:
    def __init__(self, audit_fn: Callable[[DecisionProposal], AuditedDecision]) -> None:
        self._audit_fn = audit_fn

    def audit(self, proposal: DecisionProposal) -> AuditedDecision:
        return self._audit_fn(proposal)


class HttpAuditor:
    """Client for ``POST /audit``. Give either a base URL or a ready ``httpx2.Client``
    (FastAPI's ``TestClient`` is one).

    The response is parsed back into ``AuditedDecision``, which re-runs every trace
    integrity check on the client side: a trace that is internally inconsistent is
    rejected rather than trusted.
    """

    def __init__(
        self,
        base_url: str | None = None,
        *,
        client: httpx2.Client | None = None,
        timeout: float = 30.0,
    ) -> None:
        if (base_url is None) == (client is None):
            raise ValueError("give exactly one of base_url or client")
        self._owns_client = client is None
        self._client = client or httpx2.Client(base_url=base_url or "", timeout=timeout)

    def audit(self, proposal: DecisionProposal) -> AuditedDecision:
        response = self._client.post(
            "/audit",
            content=proposal.model_dump_json(),
            headers={"content-type": "application/json"},
        )
        if response.status_code != httpx2.codes.OK:
            raise AuditRequestError(response.status_code, _error_detail(response))
        return AuditedDecision.model_validate_json(response.content)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> HttpAuditor:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
