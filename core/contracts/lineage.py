"""What a usable claim rests on: its evidence and its *evidence bases*.

These are the single definitions shared by the trace's checks, conflict weighting
(ADR-026) and confidence scoring (ADR-029), so the three can't disagree about which
sources stand behind a claim.
"""

from __future__ import annotations

from collections.abc import Mapping

from core.contracts.evidence import Claim
from core.contracts.findings import ClaimVerification
from core.contracts.ids import IdPrefix

#: A set of sources that must *all* be right for a claim to be right.
Basis = frozenset[str]


def claim_evidence(
    claim_id: str,
    claims: Mapping[str, Claim],
    verifications: Mapping[str, ClaimVerification],
) -> tuple[str, ...]:
    """The evidence a usable claim rests on, sorted.

    An observation rests on the evidence it was read from, or for a derived one on that
    of its inputs. An agent claim rests on what its verification decided on: the
    evidence its quotes come from and that of the observations it was compared with.
    """
    out: set[str] = set()
    seen: set[str] = set()

    def visit(cid: str) -> None:
        if cid in seen:
            return
        seen.add(cid)
        claim = claims.get(cid)
        if claim is None:
            return
        out.update(claim.evidence_ids if claim.author is IdPrefix.OBSERVATION else ())
        for parent in claim.derived_from:
            visit(parent)
        v = verifications.get(cid)
        if claim.author is IdPrefix.AGENT_CLAIM and v is not None:
            out.update(q.evidence_id for q in v.citations)
            for o in v.observation_ids:
                visit(o)

    visit(claim_id)
    return tuple(sorted(out))


def claim_bases(
    claim_id: str,
    claims: Mapping[str, Claim],
    verifications: Mapping[str, ClaimVerification],
    source_of: Mapping[str, str],
) -> set[Basis]:
    """The independent evidence bases a usable claim rests on (ADR-026).

    - An observation rests on one basis: every source behind its evidence. For a derived
      observation that is all the sources of its inputs, which must all be right.
    - An agent claim rests on one single-source basis per quoted evidence, plus the bases
      of the observations its verification compared it with.

    ``source_of`` maps evidence IDs to source IDs; evidence it doesn't know is skipped.
    """
    claim = claims.get(claim_id)
    if claim is None:
        return set()
    if claim.author is IdPrefix.OBSERVATION:
        found = {
            source_of[e] for e in claim_evidence(claim_id, claims, verifications) if e in source_of
        }
        return {frozenset(found)} if found else set()
    v = verifications.get(claim_id)
    if v is None:
        return set()
    out: set[Basis] = {
        frozenset({source_of[q.evidence_id]}) for q in v.citations if q.evidence_id in source_of
    }
    for o in v.observation_ids:
        out |= claim_bases(o, claims, verifications, source_of)
    return out
