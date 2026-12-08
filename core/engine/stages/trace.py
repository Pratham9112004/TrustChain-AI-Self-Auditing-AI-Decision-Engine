"""Final stage: assemble the AuditTrace from the stored artifacts (ADR-004, ADR-033).

The assembler does not read the findings from the in-memory context. It loads the
audit's inputs, every stage's output and every audit step back from the artifact store,
checks each against the receipt the pipeline took when it was written, and builds the
trace from those alone. Building the contract runs every trace integrity check, so if an
earlier stage produced an inconsistent artifact, the audit fails here instead of emitting
an invalid trace.

It then has the summarizer write the plain-language summary of the finished trace
(ADR-034) and builds the trace again with it, which re-checks the summary's citations.
It adds no reasoning of its own, so it records no audit step.
"""

from __future__ import annotations

from typing import Any, ClassVar

from core.contracts import (
    SCHEMA_VERSION,
    AuditTrace,
    IdPrefix,
    RunInfo,
    StepKind,
    compute_input_fingerprint,
    make_id,
)
from core.engine.artifacts import STEP_SLOT_PREFIX, ArtifactError, load_artifacts
from core.engine.context import AuditContext
from core.engine.stage import StageContractError, StageOutput
from core.explain import Summarizer, TemplateSummarizer

#: Slots a trace can't be built without (inputs and the verdict).
_REQUIRED = ("proposal", "policy_rules", "component_versions", "self_consistency", "verdict")


class TraceAssembler:
    name: ClassVar[str] = "trace_assembler"
    version: ClassVar[str] = "0.2.0"
    step_kind: ClassVar[StepKind | None] = None
    writes: ClassVar[frozenset[str]] = frozenset({"trace"})

    def __init__(self, summarizer: Summarizer | None = None) -> None:
        self.summarizer: Summarizer = summarizer or TemplateSummarizer()

    @property
    def summarizer_tag(self) -> str:
        return self.summarizer.tag

    def run(self, ctx: AuditContext) -> StageOutput:
        try:
            stored = load_artifacts(ctx.artifacts, ctx.run_id, ctx.receipts)
        except ArtifactError as exc:
            raise StageContractError(f"cannot assemble the trace: {exc}") from exc
        missing = [slot for slot in _REQUIRED if slot not in stored]
        if missing:
            raise StageContractError(
                f"the trace needs stored {missing}; "
                + ("no decide stage ran" if missing == ["verdict"] else "inputs were not stored")
            )
        trace = self._build(ctx, stored)
        summary = self.summarizer.summarize(trace)
        final = AuditTrace(**{**dict(trace), "summary": summary})
        return StageOutput(
            summary=f"Assembled trace {final.trace_id} from {len(stored)} stored artifact(s).",
            updates={"trace": final},
        )

    @staticmethod
    def _build(ctx: AuditContext, stored: dict[str, Any]) -> AuditTrace:
        proposal = stored["proposal"]
        consistency = stored["self_consistency"]
        sources = stored.get("sources", ())
        samples = consistency.hashes if consistency else ()
        proposal_hash = proposal.content_hash()
        fingerprint = compute_input_fingerprint(proposal_hash, sources, samples)
        versions = stored["component_versions"]
        rules = stored["policy_rules"]
        trace_id = make_id(
            IdPrefix.TRACE,
            fingerprint,
            versions.model_dump(mode="json"),
            [r.model_dump(mode="json") for r in rules],
        )
        steps = tuple(v for k, v in sorted(stored.items()) if k.startswith(STEP_SLOT_PREFIX))
        return AuditTrace(
            schema_version=SCHEMA_VERSION,
            trace_id=trace_id,
            proposal_hash=proposal_hash,
            input_fingerprint=fingerprint,
            component_versions=versions,
            run=RunInfo(run_id=ctx.run_id, started_at=ctx.started_at, finished_at=ctx.clock()),
            proposal=proposal,
            unresolved_refs=stored.get("unresolved_refs", ()),
            sources=sources,
            evidence=stored.get("evidence", ()),
            observations=stored.get("observations", ()),
            verifications=stored.get("verifications", ()),
            omissions=stored.get("omissions", ()),
            policy_rules=rules,
            policy_results=stored.get("policy_results", ()),
            conflicts=stored.get("conflicts", ()),
            missing_info=stored.get("missing_info", ()),
            review_findings=stored.get("review_findings", ()),
            prediction=None,
            self_consistency=consistency,
            steps=steps,
            verdict=stored["verdict"],
        )
