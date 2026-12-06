"""Final stage: assemble the AuditTrace from the context (ADR-004).

It adds no reasoning of its own, so it records no audit step. Building the contract
runs every trace integrity check: if any earlier stage produced an inconsistent
artifact, the audit fails here instead of emitting an invalid trace.
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import (
    SCHEMA_VERSION,
    AuditTrace,
    IdPrefix,
    RunInfo,
    StepKind,
    compute_input_fingerprint,
    make_id,
)
from core.engine.context import AuditContext
from core.engine.stage import StageContractError, StageOutput


class TraceAssembler:
    name: ClassVar[str] = "trace_assembler"
    version: ClassVar[str] = "0.1.0"
    step_kind: ClassVar[StepKind | None] = None
    writes: ClassVar[frozenset[str]] = frozenset({"trace"})

    def run(self, ctx: AuditContext) -> StageOutput:
        if ctx.verdict is None:
            raise StageContractError("the trace needs a verdict; no decide stage ran")
        samples = ctx.self_consistency.hashes if ctx.self_consistency else ()
        fingerprint = compute_input_fingerprint(ctx.proposal_hash, ctx.sources, samples)
        trace_id = make_id(
            IdPrefix.TRACE,
            fingerprint,
            ctx.component_versions.model_dump(mode="json"),
            [r.model_dump(mode="json") for r in ctx.policy_rules],
        )
        trace = AuditTrace(
            schema_version=SCHEMA_VERSION,
            trace_id=trace_id,
            proposal_hash=ctx.proposal_hash,
            input_fingerprint=fingerprint,
            component_versions=ctx.component_versions,
            run=RunInfo(run_id=ctx.run_id, started_at=ctx.started_at, finished_at=ctx.clock()),
            proposal=ctx.proposal,
            unresolved_refs=ctx.unresolved_refs,
            sources=ctx.sources,
            evidence=ctx.evidence,
            observations=ctx.observations,
            verifications=ctx.verifications,
            omissions=ctx.omissions,
            policy_rules=ctx.policy_rules,
            policy_results=ctx.policy_results,
            conflicts=ctx.conflicts,
            missing_info=ctx.missing_info,
            prediction=None,
            self_consistency=ctx.self_consistency,
            steps=ctx.steps,
            verdict=ctx.verdict,
        )
        return StageOutput(summary=f"Assembled trace {trace_id}.", updates={"trace": trace})
