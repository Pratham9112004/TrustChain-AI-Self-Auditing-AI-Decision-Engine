"""Stage ``detect_omissions``: material facts in the case file the agent never claimed.

The rule lives in ``core.verification.omissions.detect_omissions`` (ADR-023).
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import StepKind
from core.engine.context import AuditContext
from core.engine.stage import StageOutput
from core.verification.omissions import detect_omissions


class OmissionDetector:
    name: ClassVar[str] = "material_omissions"
    version: ClassVar[str] = "1.0.0"
    step_kind: ClassVar[StepKind | None] = StepKind.DETECT_OMISSIONS
    writes: ClassVar[frozenset[str]] = frozenset({"omissions"})

    def run(self, ctx: AuditContext) -> StageOutput:
        pack = ctx.pack
        if pack is None:
            return StageOutput(
                summary="No verification pack, so no field is known to be material; "
                "omissions were not checked.",
                updates={"omissions": ()},
            )
        omissions = detect_omissions(pack, ctx.proposal.claims, ctx.observations, ctx.proposal_hash)
        material_fields = sorted(f for f, s in pack.fields.items() if s.material is not None)
        summary = (
            f"Checked {len(material_fields)} material field(s) against the agent's claims: "
            + (
                f"{len(omissions)} omitted ({', '.join(o.field for o in omissions)})."
                if omissions
                else "nothing material was left out."
            )
        )
        return StageOutput(
            summary=summary,
            updates={"omissions": omissions},
            inputs=tuple(o for om in omissions for o in om.observation_ids),
        )
