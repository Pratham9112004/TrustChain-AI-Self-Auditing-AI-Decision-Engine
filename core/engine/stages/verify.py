"""Stage 2: verify each agent claim against the evidence it cites. STUB.

The stub records exactly one verification per agent claim, as the trace requires, but
does not compare anything yet:

- UNGROUNDED if the claim is observed (not derived) and none of its citations resolved;
- INSUFFICIENT otherwise, which means "not established", never "supported".

It never returns SUPPORTED or CONTRADICTED, because those need observations
(``obs_``) to compare with, and nothing reads observations yet.
"""

from __future__ import annotations

from typing import ClassVar

from core.contracts import ClaimVerification, IdPrefix, StepKind, VerificationStatus, make_id
from core.engine.context import AuditContext
from core.engine.stage import StageOutput

_EXPLANATION = {
    "ungrounded": "Cites no evidence the auditor could resolve in this case.",
    "derived": "Derived claim; recomputing derivations is not implemented yet (stub).",
    "cited": "Cited evidence resolved, but checking claims against it is not implemented "
    "yet (stub).",
}


class StubClaimVerifier:
    name: ClassVar[str] = "stub_verifier"
    version: ClassVar[str] = "0.1.0"
    step_kind: ClassVar[StepKind | None] = StepKind.VERIFY_CLAIMS
    writes: ClassVar[frozenset[str]] = frozenset({"verifications"})

    def run(self, ctx: AuditContext) -> StageOutput:
        resolved = {e.id for e in ctx.evidence}
        verifications: list[ClaimVerification] = []
        inputs: list[str] = []
        for claim in ctx.proposal.claims:
            checked = tuple(e for e in claim.evidence_ids if e in resolved)
            if claim.is_derived:
                status, why = VerificationStatus.INSUFFICIENT, "derived"
            elif checked:
                status, why = VerificationStatus.INSUFFICIENT, "cited"
            else:
                status, why = VerificationStatus.UNGROUNDED, "ungrounded"
            verifications.append(
                ClaimVerification(
                    id=make_id(IdPrefix.VERIFICATION, ctx.proposal_hash, claim.id),
                    claim_id=claim.id,
                    status=status,
                    checked_evidence_ids=checked,
                    method="stub",
                    method_version=self.version,
                    explanation=_EXPLANATION[why],
                )
            )
            inputs += [claim.id, *checked]

        return StageOutput(
            summary=(
                f"Recorded {len(verifications)} claim verification(s); claim checking is a "
                "stub, so no claim is marked supported or contradicted."
            ),
            updates={"verifications": tuple(verifications)},
            inputs=tuple(inputs),
        )
