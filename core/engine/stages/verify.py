"""Stage ``verify_claims``: one ``ClaimVerification`` per agent claim (ADR-021).

The layered checks live in ``core.verification.verifier.ClaimChecker``; this stage runs
them for every claim and turns each ruling into a contract object.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar

from core.contracts import (
    ClaimVerification,
    IdPrefix,
    StepKind,
    VerificationLayer,
    VerificationStatus,
    make_id,
)
from core.engine.context import AuditContext
from core.engine.stage import StageOutput
from core.verification.freetext import FreeTextVerifier
from core.verification.pack import VerificationPack
from core.verification.verifier import ClaimChecker

S = VerificationStatus


class ClaimVerifier:
    """Stage ``verify_claims``: one verification per agent claim."""

    name: ClassVar[str] = "layered_verifier"
    version: ClassVar[str] = "1.0.0"
    step_kind: ClassVar[StepKind | None] = StepKind.VERIFY_CLAIMS
    writes: ClassVar[frozenset[str]] = frozenset({"verifications"})

    def __init__(self, free_text: FreeTextVerifier | None = None) -> None:
        self.free_text = free_text

    @property
    def component_tag(self) -> str | None:
        return self.free_text.component_tag if self.free_text is not None else None

    def run(self, ctx: AuditContext) -> StageOutput:
        checker = ClaimChecker(ctx, self.free_text)
        verifications: list[ClaimVerification] = []
        inputs: list[str] = []
        for claim in ctx.proposal.claims:
            d = checker.decide(claim)
            checked = tuple(e for e in claim.evidence_ids if e in checker.evidence)
            verifications.append(
                ClaimVerification(
                    id=make_id(IdPrefix.VERIFICATION, ctx.proposal_hash, claim.id),
                    claim_id=claim.id,
                    status=d.status,
                    reason=d.reason,
                    layer=d.layer,
                    observation_ids=d.observation_ids,
                    citations=d.citations,
                    checked_evidence_ids=checked,
                    method=d.method,
                    method_version=d.method_version,
                    explanation=d.explanation[:4000],
                )
            )
            inputs += [claim.id, *checked, *d.observation_ids]
        return StageOutput(
            summary=_summary(verifications, ctx.pack, self.free_text),
            updates={"verifications": tuple(verifications)},
            inputs=tuple(inputs),
        )


def _summary(
    vs: Sequence[ClaimVerification],
    pack: VerificationPack | None,
    free_text: FreeTextVerifier | None,
) -> str:
    counts = {s: sum(v.status is s for v in vs) for s in S}
    llm = sum(v.layer is VerificationLayer.LLM for v in vs)
    text = (
        f"Verified {len(vs)} claim(s): {counts[S.SUPPORTED]} supported, "
        f"{counts[S.CONTRADICTED]} contradicted, {counts[S.UNSUPPORTED]} unsupported"
    )
    text += f"; {llm} decided by the LLM layer." if llm else "."
    if pack is None:
        text += " No verification pack: field maps and derivations were not available."
    if free_text is None:
        text += " No free-text verifier configured."
    return text
