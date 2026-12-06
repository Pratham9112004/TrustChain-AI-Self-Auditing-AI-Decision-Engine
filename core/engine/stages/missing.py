"""Stage ``check_completeness``: what the decision needs but the audit could not establish.

It runs after policy, so it reports the fields that rules found missing, and ranks them
by how much supplying each one alone would change the verdict. The computation lives in
``core.policy.missing`` (ADR-027).
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import StepKind
from core.engine.context import AuditContext
from core.engine.stage import StageOutput
from core.policy.missing import missing_information
from core.verification.usable import UsableClaims


class CompletenessChecker:
    name: ClassVar[str] = "missing_info_ranker"
    version: ClassVar[str] = "1.0.0"
    step_kind: ClassVar[StepKind | None] = StepKind.CHECK_COMPLETENESS
    writes: ClassVar[frozenset[str]] = frozenset({"missing_info"})

    def run(self, ctx: AuditContext) -> StageOutput:
        usable = UsableClaims(
            ctx.proposal, ctx.observations, ctx.verifications, ctx.evidence, ctx.sources
        )
        items = missing_information(
            ctx.policy_rules,
            ctx.policy_results,
            usable=usable,
            conflicts=ctx.conflicts,
            verifications=ctx.verifications,
            omissions=ctx.omissions,
            unresolved_refs=ctx.unresolved_refs,
            pack=ctx.pack,
            proposal_hash=ctx.proposal_hash,
            proposed_decision=ctx.proposal.proposed_decision,
        )
        if not items:
            summary = (
                f"Every one of the {len(ctx.policy_rules)} rule(s) had the information it "
                "needed; nothing is missing."
            )
        else:
            top = items[0]
            summary = (
                f"{len(items)} missing item(s), ranked by the blockers each would clear: "
                + ", ".join(f"{m.rank}. {m.field} ({m.reason.value})" for m in items)
                + (
                    f". Supplying {top.field} alone would clear every finding blocker."
                    if top.unblocks
                    else "."
                )
            )
        return StageOutput(
            summary=summary,
            updates={"missing_info": items},
            inputs=tuple(r.id for r in ctx.policy_results),
        )
