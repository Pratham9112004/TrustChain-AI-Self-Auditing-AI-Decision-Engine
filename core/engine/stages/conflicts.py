"""Stage ``detect_conflicts``: usable claims of one field that disagree (ADR-026).

The rule lives in ``core.conflicts.detect``. Conflicts run before policy, so a conflict
the reliability vote settles decides which value the rules are evaluated on, and one it
does not settle makes the rules hold in every reading or not be evaluable.
"""

from __future__ import annotations

from typing import ClassVar

from core.conflicts.detect import detect_conflicts
from core.contracts import StepKind
from core.engine.context import AuditContext
from core.engine.stage import StageOutput
from core.policy.pack import DEFAULT_MIN_MARGIN
from core.verification.pack import VerificationPack
from core.verification.usable import UsableClaims


def decisive_fields(ctx: AuditContext) -> set[str]:
    """Fields the decision turns on: read by a rule (or feeding one through a
    derivation), or material in the verification pack."""
    pack: VerificationPack | None = ctx.pack
    todo = [f for r in ctx.policy_rules for f in r.reads]
    out: set[str] = set()
    while todo:
        f = todo.pop()
        if f in out:
            continue
        out.add(f)
        if pack is not None:
            todo += [i for d in pack.derivations.values() if d.output == f for i in d.inputs]
    if pack is not None:
        out |= {f for f, spec in pack.fields.items() if spec.material is not None}
    return out


class ConflictDetector:
    name: ClassVar[str] = "reliability_conflicts"
    version: ClassVar[str] = "1.0.0"
    step_kind: ClassVar[StepKind | None] = StepKind.DETECT_CONFLICTS
    writes: ClassVar[frozenset[str]] = frozenset({"conflicts"})

    def run(self, ctx: AuditContext) -> StageOutput:
        usable = UsableClaims(
            ctx.proposal, ctx.observations, ctx.verifications, ctx.evidence, ctx.sources
        )
        margin = ctx.policy.conflicts.min_margin if ctx.policy else DEFAULT_MIN_MARGIN
        conflicts = detect_conflicts(
            usable,
            pack=ctx.pack,
            registry=ctx.reliability,
            min_margin=margin,
            decisive_fields=decisive_fields(ctx),
            proposal_hash=ctx.proposal_hash,
        )
        compared = [f for f in usable.fields if len(usable.of_field(f)) > 1]
        unresolved = [c.fields[0] for c in conflicts if not c.resolved]
        summary = (
            f"Compared the usable claims of {len(compared)} field(s) with more than one "
            f"reading, weighed by {ctx.reliability.version} (min margin {margin}): "
            + (
                f"{len(conflicts)} conflict(s), unresolved: {', '.join(unresolved) or 'none'}."
                if conflicts
                else "no conflict."
            )
        )
        return StageOutput(
            summary=summary,
            updates={"conflicts": conflicts},
            inputs=tuple(c.id for f in compared for c in usable.of_field(f)),
        )
