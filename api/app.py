"""REST surface for agents written in any language.

    POST /audit           body: DecisionProposal  ->  200 AuditedDecision (every verdict)
    POST /audit/sampled   body: AuditRequest      ->  200 AuditedDecision
                          (a proposal plus re-runs of the same agent, for self-consistency)
    GET  /traces/{id}     ->  200 AuditTrace (re-validated), 404 if unknown    [with storage]
    GET  /log/verify      ->  200 {ok, entries, head, errors, ...}             [with storage]
    POST /outcome         body: OutcomeReport ->  200 FeedbackResult           [with learning]
                          (404 unknown trace, 409 already has an outcome, 422 bad report)
    GET  /learning/ledger?kind=&subject=  ->  200 [LedgerEntry]                [with learning]
    GET  /learning/reliability            ->  200 {registry, source_types}     [with learning]
    GET  /learning/calibration            ->  200 CalibrationModel | null      [with learning]
    GET  /health

With a ``GraphRepository`` (``create_app(pipeline, repository=...)``), every audit is
stored and logged in the hash-chained audit log before the response is sent, so a
caller never holds a verdict the log doesn't have.

With a ``LearningLoop`` as well (``learning=...``, ADR-037), outcomes can be reported,
every audit weighs sources by the reliability learned so far (the pipeline is rebuilt
with the loop's current registry), and each ``AuditedDecision`` carries the calibrated
confidence when a calibration model is active.

A malformed proposal, or a sample from another agent or task, gets 422 with the
validation errors. If the auditor itself fails
(for example, a stage produced an inconsistent trace), the response is a plain 500. The
details are logged on the server, not sent to the caller.

Run:  uv run uvicorn api.app:app
The module-level ``app`` uses an empty evidence store, so every evidence reference
is unresolved until evidence adapters exist. Tests and demos pass their own pipeline.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from typing import Any

from fastapi import FastAPI, HTTPException, Response
from pydantic import ValidationError

from core.contracts import (
    AuditedDecision,
    AuditRequest,
    AuditTrace,
    DecisionProposal,
    FeedbackResult,
    LedgerKind,
    OutcomeReport,
)
from core.engine import AuditPipeline, InMemoryEvidenceStore, StageContractError, default_pipeline
from core.feedback import DuplicateOutcomeError, LearningLoop
from core.graph import GraphRepository
from core.graph.persist import GraphStoreError
from core.ledger import verify_log

log = logging.getLogger(__name__)


def create_app(
    pipeline: AuditPipeline | None = None,
    *,
    repository: GraphRepository | None = None,
    learning: LearningLoop | None = None,
) -> FastAPI:
    if learning is not None and repository is None:
        raise ValueError("learning from outcomes needs the repository the audits are stored in")
    base = pipeline or default_pipeline(InMemoryEvidenceStore())
    current = {"auditor": base}

    def auditor() -> AuditPipeline:
        """The pipeline, rebuilt whenever the learned reliability registry has changed."""
        if learning is None:
            return base
        registry = learning.registry()
        if current["auditor"].component_versions.source_priors != registry.version:
            current["auditor"] = base.with_reliability(registry)
        return current["auditor"]

    app = FastAPI(
        title="TrustChain auditor",
        version="0.1.0",
        summary="An independent audit layer for AI agent decisions.",
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "auditor": base.component_versions.auditor}

    def run(proposal: DecisionProposal, samples: tuple[DecisionProposal, ...] = ()) -> Response:
        try:
            result = auditor().audit(proposal, samples)
        except (ValidationError, StageContractError):
            log.exception("audit of %s failed", proposal.id)
            raise HTTPException(status_code=500, detail="audit failed") from None
        if repository is not None:
            repository.save(result.trace)
        if learning is not None:
            result = learning.calibrate(result)
        # Already validated by the contracts; serialize directly instead of re-validating.
        return Response(content=result.model_dump_json(), media_type="application/json")

    @app.post("/audit", response_model=AuditedDecision)
    def audit(proposal: DecisionProposal) -> Response:
        return run(proposal)

    @app.post("/audit/sampled", response_model=AuditedDecision)
    def audit_sampled(request: AuditRequest) -> Response:
        return run(request.proposal, request.samples)

    if repository is not None:
        store = repository

        @app.get("/traces/{trace_id}", response_model=AuditTrace)
        def get_trace(trace_id: str) -> Response:
            try:
                trace = store.load_trace(trace_id)
            except KeyError:
                raise HTTPException(status_code=404, detail="no such trace") from None
            except ValidationError:
                log.exception("stored trace %s no longer validates", trace_id)
                raise HTTPException(status_code=500, detail="stored trace is invalid") from None
            return Response(content=trace.model_dump_json(), media_type="application/json")

        @app.get("/log/verify")
        def verify() -> dict[str, Any]:
            return asdict(verify_log(store.database))

    if learning is not None:
        loop = learning

        @app.post("/outcome", response_model=FeedbackResult)
        def outcome(report: OutcomeReport) -> Response:
            try:
                result = loop.record(report)
            except KeyError:
                raise HTTPException(status_code=404, detail="no such trace") from None
            except (DuplicateOutcomeError, GraphStoreError) as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from None
            except ValueError as exc:  # adapter, payload or feedback mismatch
                raise HTTPException(status_code=422, detail=str(exc)) from None
            return Response(content=result.model_dump_json(), media_type="application/json")

        @app.get("/learning/ledger")
        def ledger(kind: LedgerKind | None = None, subject: str | None = None) -> Response:
            entries = loop.ledger(kind, subject)
            body = "[" + ",".join(e.model_dump_json() for e in entries) + "]"
            return Response(content=body, media_type="application/json")

        @app.get("/learning/reliability")
        def reliability() -> dict[str, Any]:
            registry = loop.registry()
            return {
                "registry": registry.version,
                "source_types": {
                    p.source_type: {
                        "alpha": p.prior.alpha,
                        "beta": p.prior.beta,
                        "mean": p.prior.mean,
                        "note": p.note,
                    }
                    for p in registry.priors
                },
            }

        @app.get("/learning/calibration")
        def calibration() -> Response:
            model = loop.calibration()
            body = "null" if model is None else model.model_dump_json()
            return Response(content=body, media_type="application/json")

    return app


app = create_app()
