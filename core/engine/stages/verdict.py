"""Stage 7: the verdict (ADR-032).

Blockers, warnings and the verdict code come from ``core.contracts``
(``compute_blockers``, ``compute_warnings``, ``decide_verdict``), the same functions the
trace uses to check the verdict, so the engine and the contract can't disagree. The rule:

- a violated hard constraint (``POLICY_DENY``) -> BLOCK;
- any other blocker (conflict, low confidence, blocking missing info, ...) -> ESCALATE;
- warnings only -> ALLOW_WITH_WARNINGS;
- nothing -> ALLOW.

The rationale is a template that cites every blocker and warning subject in the graph.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import ClassVar

from core.contracts import (
    Blocker,
    BlockerCode,
    BlockerLevel,
    IdPrefix,
    Rationale,
    StepKind,
    Verdict,
    VerdictWarning,
    compute_blockers,
    compute_warnings,
    decide_verdict,
    make_id,
)
from core.engine.context import AuditContext
from core.engine.stage import StageContractError, StageOutput

#: Blocker codes whose subject is not a node of the trace, so it can't be cited.
_UNCITABLE = frozenset({BlockerCode.LOW_CONFIDENCE, BlockerCode.UNRESOLVED_REFERENCE})

#: Subjects listed per code; the rest are counted. Keeps the rationale bounded (the
#: contract caps it at 4000 characters) however many findings an audit has.
MAX_LISTED = 5


def _cite(x: Blocker | VerdictWarning) -> str | None:
    """The subject as an inline citation, plain if it is not a node, None if absent."""
    if x.subject is None:
        return None
    return x.subject if isinstance(x, Blocker) and x.code in _UNCITABLE else f"[{x.subject}]"


def _group(items: Iterable[Blocker | VerdictWarning]) -> tuple[str, list[str]]:
    """``code [id], [id] and N more; code`` in first-seen order of the codes, and the
    node IDs it cites."""
    by_code: dict[str, list[Blocker | VerdictWarning]] = {}
    for x in items:
        by_code.setdefault(x.code.value, []).append(x)
    parts, cited = [], []
    for code, xs in by_code.items():
        shown = [c for x in xs[:MAX_LISTED] if (c := _cite(x)) is not None]
        cited += [c[1:-1] for c in shown if c.startswith("[")]
        rest = len(xs) - MAX_LISTED
        text = f"{code} {', '.join(shown)}" if shown else code
        parts.append(text + (f" and {rest} more" if rest > 0 else ""))
    return "; ".join(parts), cited


class VerdictEngine:
    name: ClassVar[str] = "verdict_rules"
    version: ClassVar[str] = "1.0.0"
    step_kind: ClassVar[StepKind | None] = StepKind.DECIDE
    writes: ClassVar[frozenset[str]] = frozenset({"verdict"})

    def run(self, ctx: AuditContext) -> StageOutput:
        if ctx.confidence is None:
            raise StageContractError("decide needs a confidence assessment first")
        proposed = ctx.proposal.proposed_decision
        findings = {
            "proposed_decision": proposed,
            "policy_results": ctx.policy_results,
            "conflicts": ctx.conflicts,
            "missing_info": ctx.missing_info,
            "verifications": ctx.verifications,
            "review_findings": ctx.review_findings,
        }
        blockers = compute_blockers(
            **findings,
            omissions=ctx.omissions,
            unresolved_refs=ctx.unresolved_refs,
            confidence=ctx.confidence,
        )
        warnings = compute_warnings(**findings)
        code = decide_verdict(blockers, warnings)
        rationale = self._rationale(ctx, code.name, blockers, warnings)
        verdict = Verdict(
            id=make_id(IdPrefix.VERDICT, ctx.proposal_hash),
            proposal_id=ctx.proposal.id,
            proposed_decision=proposed,
            code=code,
            blockers=blockers,
            warnings=warnings,
            confidence=ctx.confidence,
            rationale=rationale,
        )
        consumed = (
            *ctx.verifications,
            *ctx.omissions,
            *ctx.conflicts,
            *ctx.policy_results,
            *ctx.missing_info,
            *ctx.review_findings,
        )
        blocking = sum(b.level is BlockerLevel.BLOCK for b in blockers)
        return StageOutput(
            summary=(
                f"Verdict {code.name} on the proposed {proposed.value}: {blocking} blocking "
                f"and {len(blockers) - blocking} escalating blocker(s), "
                f"{len(warnings)} warning(s)."
            ),
            updates={"verdict": verdict},
            inputs=(ctx.proposal.id, *(f.id for f in consumed)),
        )

    def _rationale(
        self,
        ctx: AuditContext,
        code: str,
        blockers: tuple[Blocker, ...],
        warnings: tuple[VerdictWarning, ...],
    ) -> Rationale:
        assert ctx.confidence is not None
        parts = [f"Agent proposed {ctx.proposal.proposed_decision.value}; verdict {code}."]
        cited: list[str] = []
        for label, items in (
            ("Violates", [b for b in blockers if b.level is BlockerLevel.BLOCK]),
            ("Needs a person", [b for b in blockers if b.level is BlockerLevel.ESCALATE]),
            ("Warnings", list(warnings)),
        ):
            if items:
                text, ids = _group(items)
                parts.append(f"{label}: {text}.")
                cited += ids
        if not blockers and not warnings:
            parts.append("No blockers and no warnings.")
        conf = ctx.confidence
        parts.append(
            f"Confidence {conf.overall:.2f} ({conf.calibration.value}; threshold "
            f"{conf.escalation_threshold:.2f})."
        )
        return Rationale(
            text=" ".join(parts),
            cited_ids=tuple(dict.fromkeys(cited)),
            generator="template",
            generator_version=self.version,
        )
