"""Stage 7: the verdict (ADR-007). STUB decision rule, real blockers.

Blockers come from ``core.contracts.compute_blockers``, the same function the trace uses
to check the verdict, so the engine and the contract can't disagree about them. The stub
rule is deliberately conservative:

- any blocker -> ESCALATE_TO_HUMAN;
- no blockers -> the agent's proposed decision.

Choosing between DENY and ESCALATE when a policy denies is left to the real decider.
"""

from __future__ import annotations

from collections import Counter
from typing import ClassVar

from core.contracts import (
    Decision,
    IdPrefix,
    Rationale,
    StepKind,
    Verdict,
    compute_blockers,
    make_id,
)
from core.engine.context import AuditContext
from core.engine.stage import StageContractError, StageOutput


class StubDecider:
    name: ClassVar[str] = "stub_decider"
    version: ClassVar[str] = "0.2.0"
    step_kind: ClassVar[StepKind | None] = StepKind.DECIDE
    writes: ClassVar[frozenset[str]] = frozenset({"verdict"})

    def run(self, ctx: AuditContext) -> StageOutput:
        if ctx.confidence is None:
            raise StageContractError("decide needs a confidence assessment first")
        proposed = ctx.proposal.proposed_decision
        blockers = compute_blockers(
            policy_results=ctx.policy_results,
            conflicts=ctx.conflicts,
            missing_info=ctx.missing_info,
            verifications=ctx.verifications,
            omissions=ctx.omissions,
            unresolved_refs=ctx.unresolved_refs,
            confidence=ctx.confidence,
        )
        decision = Decision.ESCALATE_TO_HUMAN if blockers else proposed

        counts = Counter(b.code.value for b in blockers)
        reasons = ", ".join(f"{code} x{n}" for code, n in sorted(counts.items()))
        conf = ctx.confidence
        text = (
            f"Agent proposed {proposed.value}; auditor decided {decision.value}. "
            + (f"Blockers: {reasons}. " if blockers else "No blockers. ")
            + f"Confidence {conf.overall:.2f} ({conf.calibration.value}; threshold "
            f"{conf.escalation_threshold:.2f})."
        )
        verdict = Verdict(
            id=make_id(IdPrefix.VERDICT, ctx.proposal_hash),
            proposal_id=ctx.proposal.id,
            proposed_decision=proposed,
            decision=decision,
            blockers=blockers,
            confidence=ctx.confidence,
            rationale=Rationale(text=text, generator="template", generator_version=self.version),
        )
        findings = (
            *ctx.verifications,
            *ctx.omissions,
            *ctx.conflicts,
            *ctx.policy_results,
            *ctx.missing_info,
        )
        return StageOutput(
            summary=f"Decided {decision.value} with {len(blockers)} blocker(s).",
            updates={"verdict": verdict},
            inputs=(ctx.proposal.id, *(f.id for f in findings)),
        )
