"""The claims the auditor may act on, and the evidence and sources they rest on.

After verification, only two kinds of claim are *usable* (ADR-008): the auditor's own
observations (``obs_``), and agent claims the verifier found SUPPORTED. Conflict
detection, policy evaluation and the missing-information check all work on this set,
never on what the agent merely asserted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType

from core.contracts import (
    Claim,
    ClaimVerification,
    DecisionProposal,
    Evidence,
    IdPrefix,
    Source,
    VerificationStatus,
    claim_evidence,
)


def _order(claim: Claim) -> tuple[bool, str]:
    """Observations first (the auditor's own reading), then agent claims; by ID."""
    return (claim.author is not IdPrefix.OBSERVATION, claim.id)


class UsableClaims:
    def __init__(
        self,
        proposal: DecisionProposal,
        observations: Iterable[Claim],
        verifications: Iterable[ClaimVerification],
        evidence: Iterable[Evidence],
        sources: Iterable[Source],
    ) -> None:
        observations = tuple(observations)
        self.proposal = proposal
        self.verifications = {v.claim_id: v for v in verifications}
        self.claims = {c.id: c for c in (*proposal.claims, *observations)}
        supported = {
            cid for cid, v in self.verifications.items() if v.status is VerificationStatus.SUPPORTED
        }
        usable = [*observations, *(c for c in proposal.claims if c.id in supported)]
        self._by_field: dict[str, list[Claim]] = {}
        for c in sorted(usable, key=_order):
            self._by_field.setdefault(c.field, []).append(c)
        self._source_of = {e.id: e.provenance.source_id for e in evidence}
        self._source_type = {s.id: s.source_type for s in sources}

    @property
    def fields(self) -> tuple[str, ...]:
        """Fields with at least one usable claim, sorted."""
        return tuple(sorted(self._by_field))

    def of_field(self, field: str) -> tuple[Claim, ...]:
        """Usable claims about ``field``: observations first, then agent claims, by ID."""
        return tuple(self._by_field.get(field, ()))

    def asserted(self, field: str) -> tuple[Claim, ...]:
        """Every agent claim about ``field``, whatever its verification status."""
        return tuple(c for c in self.proposal.claims if c.field == field)

    def evidence_of(self, claim_id: str) -> tuple[str, ...]:
        """The evidence a usable claim rests on (``core.contracts.claim_evidence``)."""
        return claim_evidence(claim_id, self.claims, self.verifications)

    @property
    def evidence_sources(self) -> Mapping[str, str]:
        """Evidence ID -> the source it is an excerpt of."""
        return MappingProxyType(self._source_of)

    def sources_of(self, claim_id: str) -> tuple[str, ...]:
        """Distinct sources behind a usable claim, sorted."""
        found = {self._source_of.get(e) for e in self.evidence_of(claim_id)}
        return tuple(sorted(s for s in found if s is not None))

    def source_type(self, source_id: str) -> str:
        return self._source_type.get(source_id, "unknown")
