"""Stage 4: evaluate the policy snapshot. STUB.

The trace needs exactly one result per snapshotted rule. Without an evaluator,
NOT_EVALUABLE is the only honest status, and the rule's ``on_missing`` effect (by
default escalate) applies. The default pipeline has an empty snapshot.
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import IdPrefix, PolicyResult, PolicyStatus, StepKind, make_id
from core.engine.context import AuditContext
from core.engine.stage import StageOutput


class StubPolicyEvaluator:
    name: ClassVar[str] = "stub_policy"
    version: ClassVar[str] = "0.1.0"
    step_kind: ClassVar[StepKind | None] = StepKind.EVALUATE_POLICY
    writes: ClassVar[frozenset[str]] = frozenset({"policy_results"})

    def run(self, ctx: AuditContext) -> StageOutput:
        results = tuple(
            PolicyResult(
                id=make_id(IdPrefix.POLICY_RESULT, ctx.proposal_hash, rule.id, rule.version),
                rule_id=rule.id,
                rule_version=rule.version,
                status=PolicyStatus.NOT_EVALUABLE,
                effect=rule.on_missing,
            )
            for rule in ctx.policy_rules
        )
        return StageOutput(
            summary=(
                f"Policy evaluation is not implemented yet (stub); {len(results)} rule(s) "
                "recorded as not evaluable."
            ),
            updates={"policy_results": results},
            inputs=tuple(r.id for r in ctx.policy_rules),
        )
