"""Stage 1: resolve every reference the agent made, in the proposal's case (ADR-006).

The auditor fetches each cited evidence item and source from the store itself. Evidence
pulls in its source, so provenance is always in the trace. ``rule_`` citations resolve
only against the policy snapshot. Anything else (unknown IDs, another case's records)
goes to ``unresolved_refs``, where it blocks approval instead of being dropped.

Reading observations from the evidence (``StepKind.OBSERVE``) is a separate, later stage.
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import Evidence, IdPrefix, Source, StepKind, kind_of
from core.engine.context import AuditContext
from core.engine.stage import StageContractError, StageOutput


class ReferenceResolver:
    name: ClassVar[str] = "reference_resolver"
    version: ClassVar[str] = "0.1.0"
    step_kind: ClassVar[StepKind | None] = StepKind.RESOLVE_REFERENCES
    writes: ClassVar[frozenset[str]] = frozenset({"sources", "evidence", "unresolved_refs"})

    def run(self, ctx: AuditContext) -> StageOutput:
        case = ctx.case_id
        rule_ids = {r.id for r in ctx.policy_rules}
        sources: dict[str, Source] = {}
        evidence: dict[str, Evidence] = {}
        unresolved: list[str] = []

        for ref in ctx.proposal.external_refs():
            kind = kind_of(ref)
            if kind is IdPrefix.EVIDENCE and (ev := ctx.store.get_evidence(ref, case)):
                src = ctx.store.get_source(ev.provenance.source_id, case)
                if src is None:
                    raise StageContractError(
                        f"store returned evidence {ev.id} without its source "
                        f"{ev.provenance.source_id}"
                    )
                evidence[ev.id] = ev
                sources[src.id] = src
            elif kind is IdPrefix.SOURCE and (src := ctx.store.get_source(ref, case)):
                sources[src.id] = src
            elif not (kind is IdPrefix.RULE and ref in rule_ids):
                unresolved.append(ref)

        return StageOutput(
            summary=(
                f"Resolved {len(evidence)} evidence item(s) and {len(sources)} source(s) in "
                f"case {case}; {len(unresolved)} agent reference(s) did not resolve."
            ),
            updates={
                "sources": tuple(sources[k] for k in sorted(sources)),
                "evidence": tuple(evidence[k] for k in sorted(evidence)),
                "unresolved_refs": tuple(unresolved),
            },
            inputs=(ctx.proposal.id,),
        )
