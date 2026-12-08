"""Stage ``evaluate_policy``: every snapshotted rule -> PASS / FAIL / NOT_EVALUABLE.

The rule semantics live in ``core.policy.evaluate`` (ADR-025). Rules are evaluated only
on usable claims, with the conflicts found by the previous stage deciding which values
count; an LLM never takes part.
"""

from __future__ import annotations

from collections import Counter
from typing import ClassVar

from core.contracts import StepKind
from core.engine.context import AuditContext
from core.engine.stage import StageOutput
from core.policy.evaluate import evaluate_policy
from core.verification.usable import UsableClaims


class PolicyEvaluator:
    name: ClassVar[str] = "policy_engine"
    version: ClassVar[str] = "1.0.0"
    step_kind: ClassVar[StepKind | None] = StepKind.EVALUATE_POLICY
    writes: ClassVar[frozenset[str]] = frozenset({"policy_results"})

    def run(self, ctx: AuditContext) -> StageOutput:
        usable = UsableClaims(
            ctx.proposal, ctx.observations, ctx.verifications, ctx.evidence, ctx.sources
        )
        results = evaluate_policy(
            ctx.policy_rules,
            proposal=ctx.proposal,
            sources=ctx.sources,
            usable=usable,
            conflicts=ctx.conflicts,
            proposal_hash=ctx.proposal_hash,
            verifications=ctx.verifications,
        )
        pack = ctx.component_versions.policy_pack
        if not results:
            summary = f"Policy pack {pack} has no rules for this task; nothing evaluated."
        else:
            counts = Counter(r.status.value for r in results)
            summary = f"Evaluated {len(results)} rule(s) of {pack}: " + ", ".join(
                f"{n} {s}" for s, n in sorted(counts.items())
            )
            summary += "."
        return StageOutput(
            summary=summary,
            updates={"policy_results": results},
            inputs=(
                *(r.id for r in ctx.policy_rules),
                *(c for r in results for c in r.claim_ids),
                *(c.id for c in ctx.conflicts),
                *(x for r in results for x in r.subject_ids if x.startswith("cv_")),
            ),
        )
