"""REST surface for agents written in any language.

    POST /audit   body: DecisionProposal  ->  200 AuditedDecision (for every verdict)
    GET  /health

A malformed proposal gets 422 with the validation errors. If the auditor itself fails
(for example, a stage produced an inconsistent trace), the response is a plain 500. The
details are logged on the server, not sent to the caller.

Run:  uv run uvicorn api.app:app
The module-level ``app`` uses an empty evidence store, so every evidence reference
is unresolved until evidence adapters exist. Tests and demos pass their own pipeline.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Response
from pydantic import ValidationError

from core.contracts import AuditedDecision, DecisionProposal
from core.engine import AuditPipeline, InMemoryEvidenceStore, StageContractError, default_pipeline

log = logging.getLogger(__name__)


def create_app(pipeline: AuditPipeline | None = None) -> FastAPI:
    auditor = pipeline or default_pipeline(InMemoryEvidenceStore())
    app = FastAPI(
        title="TrustChain auditor",
        version="0.1.0",
        summary="An independent audit layer for AI agent decisions.",
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "auditor": auditor.component_versions.auditor}

    @app.post("/audit", response_model=AuditedDecision)
    def audit(proposal: DecisionProposal) -> Response:
        try:
            result = auditor.audit(proposal)
        except (ValidationError, StageContractError):
            log.exception("audit of %s failed", proposal.id)
            raise HTTPException(status_code=500, detail="audit failed") from None
        # Already validated by the contracts; serialize directly instead of re-validating.
        return Response(content=result.model_dump_json(), media_type="application/json")

    return app


app = create_app()
