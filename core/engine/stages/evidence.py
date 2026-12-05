"""Stage 1: resolve every reference the agent made, and gather the case file (ADR-006/023).

The auditor fetches each cited evidence item and source from the store itself. Evidence
pulls in its source, so provenance is always in the trace. ``rule_`` citations resolve
only against the policy snapshot. Anything else (unknown IDs, another case's records)
goes to ``unresolved_refs``, where it blocks approval instead of being dropped.

The stage also sweeps the **case file**: every evidence item the store holds for this
case, cited or not. The auditor needs it to notice what the agent left out (omissions),
and it is part of what the auditor was given, so it enters ``input_fingerprint``.
Shared reference data joins the trace only when cited.

Reading observations from the evidence (``StepKind.OBSERVE``) is a separate, later stage.
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import Evidence, IdPrefix, Source, StepKind, kind_of
from core.engine.context import AuditContext
from core.engine.stage import StageContractError, StageOutput


class ReferenceResolver:
    name: ClassVar[str] = "reference_resolver"
    version: ClassVar[str] = "0.2.0"
    step_kind: ClassVar[StepKind | None] = StepKind.RESOLVE_REFERENCES
    writes: ClassVar[frozenset[str]] = frozenset({"sources", "evidence", "unresolved_refs"})

    def __init__(self, *, sweep_case_file: bool = True) -> None:
        self.sweep_case_file = sweep_case_file

    def run(self, ctx: AuditContext) -> StageOutput:
        case = ctx.case_id
        rule_ids = {r.id for r in ctx.policy_rules}
        sources: dict[str, Source] = {}
        evidence: dict[str, Evidence] = {}
        unresolved: list[str] = []

        def add(ev: Evidence) -> None:
            src = ctx.store.get_source(ev.provenance.source_id, case)
            if src is None:
                raise StageContractError(
                    f"store returned evidence {ev.id} without its source {ev.provenance.source_id}"
                )
            evidence[ev.id] = ev
            sources[src.id] = src

        for ref in ctx.proposal.external_refs():
            kind = kind_of(ref)
            if kind is IdPrefix.EVIDENCE and (ev := ctx.store.get_evidence(ref, case)):
                add(ev)
            elif kind is IdPrefix.SOURCE and (src := ctx.store.get_source(ref, case)):
                sources[src.id] = src
            elif not (kind is IdPrefix.RULE and ref in rule_ids):
                unresolved.append(ref)
        cited = len(evidence)
        if self.sweep_case_file:
            for ev in ctx.store.list_evidence(case):
                add(ev)

        swept = len(evidence) - cited
        return StageOutput(
            summary=(
                f"Resolved {cited} cited evidence item(s) in case {case}"
                + (f", plus {swept} uncited item(s) from the case file" if swept else "")
                + f"; {len(sources)} source(s) in all; {len(unresolved)} agent reference(s) "
                "did not resolve."
            ),
            updates={
                "sources": tuple(sources[k] for k in sorted(sources)),
                "evidence": tuple(evidence[k] for k in sorted(evidence)),
                "unresolved_refs": tuple(unresolved),
            },
            inputs=(ctx.proposal.id,),
        )
