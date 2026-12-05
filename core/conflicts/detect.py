"""Conflicting evidence across sources, resolved by reliability weighting (ADR-026).

For each field, the usable claims (the auditor's observations and SUPPORTED agent
claims) are split into **sides**: groups whose values agree under the field's comparison
rules (type, unit, tolerance from the verification pack). One side: no conflict. Two or
more: a ``Conflict``, weighed as follows.

**Evidence bases.** A claim rests on one or more *bases*, each a set of sources that must
all be right for the claim to be right: a read observation on its source; a derived
observation on all the sources of its inputs; an agent claim on the source of each
quote and on the bases of the observations it was verified against. A basis is counted
once per side, however many claims share it.

**Weight.** Each source type has a hand-set Beta reliability prior (ADR-016); a source's
reliability ``r`` is its mean. A basis is right with ``r_b = prod(r_s)`` (sources
assumed independent). A side's weight is ``sum(log(r_b / (1 - r_b)))`` over its distinct
bases, and its share is the softmax of the weights. Under the stated assumptions
(independent bases, exactly one side true, uniform prior over sides), the share is the
naive-Bayes posterior that the side is the true one. The priors are not calibrated, so
it is reported as a *share*, never as a probability (principle 7).

**Resolution.** Resolved only if ``share(top) - share(runner-up) >= min_margin`` (from
the policy pack, default 0.5: e.g. 0.75 vs 0.25 for two sides) and the margin is not
zero: a tie is never broken by ID order. The chosen claim is the
top side's first observation. Otherwise the conflict stays UNRESOLVED and blocks
approval. A source type with no declared prior has ``r = 0.5``, weight 0: it can never
tip a vote.

Free-text fields are never split: code cannot tell whether two texts disagree.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from core.contracts import (
    Claim,
    Conflict,
    ConflictKind,
    ConflictResolution,
    ConflictSide,
    IdPrefix,
    make_id,
)
from core.contracts.findings import resolves
from core.evidence.reliability import SourceRegistry
from core.verification.matching import Agreement, compare, infer_spec
from core.verification.pack import FieldType, VerificationPack
from core.verification.usable import UsableClaims

METHOD = "reliability_vote_v1"

#: Severity of a conflict on a field that a rule reads (or feeds) or that is material.
DECISIVE_SEVERITY = 1.0
#: Severity of a conflict on any other field.
OTHER_SEVERITY = 0.5

Basis = frozenset[str]


def _bases(claim: Claim, usable: UsableClaims) -> set[Basis]:
    if claim.author is IdPrefix.OBSERVATION:
        sources = usable.sources_of(claim.id)
        return {frozenset(sources)} if sources else set()
    # A usable agent claim is SUPPORTED, so it has a verification, and the observations
    # that verification names are in the audit.
    out: set[Basis] = set()
    v = usable.verifications[claim.id]
    for q in v.citations:
        src = usable.source_of(q.evidence_id)
        if src is not None:
            out.add(frozenset({src}))
    for o in v.observation_ids:
        out |= _bases(usable.claims[o], usable)
    return out


def reliability(source_id: str, usable: UsableClaims, registry: SourceRegistry) -> float:
    """A source's reliability: the mean of its source type's prior (0.5 if undeclared)."""
    return registry.prior(usable.source_type(source_id)).prior.mean


def basis_weight(basis: Basis, usable: UsableClaims, registry: SourceRegistry) -> float:
    """Log-odds that every source of the basis is right."""
    r = math.prod(reliability(s, usable, registry) for s in sorted(basis))
    return math.log(r / (1.0 - r))


def softmax(weights: list[float]) -> list[float]:
    top = max(weights)
    exps = [math.exp(w - top) for w in weights]
    total = sum(exps)
    return [e / total for e in exps]


def split_into_sides(claims: Iterable[Claim], pack: VerificationPack | None) -> list[list[Claim]]:
    """Greedy grouping in the given order: a claim joins the first side whose first claim
    it agrees with, or starts a new side. Only a CONTRADICT verdict separates values."""
    sides: list[list[Claim]] = []
    for c in claims:
        spec = (pack.field(c.field) if pack else None) or infer_spec(c.value)
        for side in sides:
            rep = side[0]
            cmp = compare(c.value, rep.value, spec, claimed_unit=c.unit, observed_unit=rep.unit)
            if cmp.agreement is not Agreement.CONTRADICT:
                side.append(c)
                break
        else:
            sides.append([c])
    return sides


def _describe(side: ConflictSide, usable: UsableClaims) -> str:
    unit = f" {side.unit}" if side.unit else ""
    types = sorted({usable.source_type(s) for s in side.source_ids}) or ["no source"]
    return f"{'/'.join(types)} says {side.value!r}{unit} (share {side.share:.2f})"


def detect_conflicts(
    usable: UsableClaims,
    *,
    pack: VerificationPack | None,
    registry: SourceRegistry,
    min_margin: float,
    decisive_fields: Iterable[str],
    proposal_hash: str,
) -> tuple[Conflict, ...]:
    """One ``Conflict`` per field whose usable claims disagree, in field order."""
    decisive = set(decisive_fields)
    out: list[Conflict] = []
    for field in usable.fields:
        spec = pack.field(field) if pack else None
        claims = usable.of_field(field)
        if (spec or infer_spec(claims[0].value)).type is FieldType.TEXT:
            continue
        groups = split_into_sides(claims, pack)
        if len(groups) < 2:
            continue
        weighed = []
        for group in groups:
            bases = set().union(*(_bases(c, usable) for c in group))
            weight = sum(basis_weight(b, usable, registry) for b in sorted(bases, key=sorted))
            sources = sorted({s for b in bases for s in b})
            weighed.append((group, weight, sources))
        shares = softmax([w for _, w, _ in weighed])
        order = sorted(range(len(weighed)), key=lambda i: (-shares[i], weighed[i][0][0].id))
        sides = tuple(
            ConflictSide(
                claim_ids=tuple(c.id for c in weighed[i][0]),
                value=weighed[i][0][0].value,
                unit=weighed[i][0][0].unit,
                source_ids=tuple(weighed[i][2]),
                weight=weighed[i][1],
                share=shares[i],
            )
            for i in order
        )
        margin = sides[0].share - sides[1].share
        clear = resolves(margin, min_margin)
        said = "; ".join(_describe(s, usable) for s in sides)
        verdict = (
            f"margin {margin:.2f} >= {min_margin}: resolved to the first."
            if clear
            else f"margin {margin:.2f} < {min_margin}: unresolved."
        )
        resolution = None
        if clear:
            top = [usable.claims[c] for c in sides[0].claim_ids]
            chosen = next((c for c in top if c.author is IdPrefix.OBSERVATION), top[0])
            resolution = ConflictResolution(
                method=METHOD,
                chosen_claim_id=chosen.id,
                rationale=(
                    f"Reliability vote over {registry.version} (hand-set priors, not "
                    f"calibrated): {said}; {verdict}"
                ),
            )
        out.append(
            Conflict(
                id=make_id(IdPrefix.CONFLICT, proposal_hash, field),
                kind=ConflictKind.VALUE_MISMATCH,
                fields=(field,),
                claim_ids=tuple(c for s in sides for c in s.claim_ids),
                severity=DECISIVE_SEVERITY if field in decisive else OTHER_SEVERITY,
                description=f"{field}: {said}; {verdict}",
                sides=sides,
                min_margin=min_margin,
                resolution=resolution,
            )
        )
    return tuple(out)
