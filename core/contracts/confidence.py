"""Confidence scoring: a decomposed, recomputable heuristic (ADR-029).

``overall`` is meant to become "how likely is the *proposed* decision correct". Until
outcomes calibrate it (a later phase), it is a **score**, not a probability
(principle 7): every breakdown is labelled ``uncalibrated``.

Method ``evidence_product_v1``. Each component is in [0, 1], where 1 means "no reason
for doubt from this angle":

``claim_support``
    Credited share of the agent's claims: SUPPORTED by deterministic code earns 1,
    SUPPORTED by the LLM layer alone earns ``LLM_SUPPORT_CREDIT`` (the LLM is never the
    only gate, principle 1), anything else earns 0. A proposal with no claims scores 0.
``source_reliability``
    Mean, over the SUPPORTED agent claims, of how likely the evidence behind each is
    right. A claim rests on independent *bases* (``lineage.claim_bases``); a basis is
    right if all its sources are (``prod r_s``), and a claim is wrong only if every
    basis is (noisy-OR: ``1 - prod(1 - r_b)``). ``r_s`` is the mean of the source type's
    hand-set prior. 0 if no claim is supported.
``agreement`` (only when self-consistency samples were given)
    Share of all runs, the original included, that reached the proposed decision:
    ``(k + 1) / (n + 1)`` over the ``n`` distinct re-runs that differ from the original.
    All agreeing is neutral (1.0); no sample can drive it to 0.
``conflict``
    ``prod(1 - severity * doubt)`` over conflicts; ``doubt`` is the share left to the
    losing sides (``1 - top share``), or for a conflict with no sides 0 if resolved and
    ``UNWEIGHED_CONFLICT_DOUBT`` if not.
``completeness``
    ``1 - sum(impact weight) / n``, where ``n`` counts the fields the policy rules read
    plus any other field listed as missing (a derived field's missing inputs), and a
    blocking item weighs 1, a degrading one 0.5. 1.0 when nothing is required.
``policy_flags``
    ``1 - (soft rules that failed with effect FLAG) / (rules evaluated)``. Flags never
    block; this is how they count (ADR-008).

**Combination:** ``overall = prod(value_i ** weight_i)``, a weighted product. A neutral
component (1.0) changes nothing; any component at 0 with a positive weight makes the
overall 0; every component moves the overall in its own direction. The weights are
exponents ("how much of this doubt to count"), set per domain in the policy pack.

Everything here is a pure function of what the trace records, so ``AuditTrace``
recomputes the breakdown and rejects one its own findings don't produce.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from enum import StrEnum

from pydantic import Field

from core.contracts.assessment import CalibrationStatus, ConfidenceBreakdown, ConfidenceComponent
from core.contracts.common import ContentHash, Contract, Decision
from core.contracts.evidence import Claim, Evidence, Source
from core.contracts.findings import (
    ClaimVerification,
    Conflict,
    MissingImpact,
    MissingInfo,
    VerificationLayer,
    VerificationStatus,
)
from core.contracts.ids import ProposalId
from core.contracts.lineage import claim_bases
from core.contracts.policy import BasePolicyRule, PolicyResult, PolicyStatus, RuleEffect
from core.contracts.proposal import DecisionProposal

METHOD = "evidence_product_v1"

#: Below this the verdict cannot be APPROVE, unless the policy pack sets another value.
DEFAULT_ESCALATION_THRESHOLD = 0.5

#: Credit for a claim only the LLM layer supported (a deterministic match earns 1).
LLM_SUPPORT_CREDIT = 0.5

#: Doubt left by an unresolved conflict that was not weighed into sides.
UNWEIGHED_CONFLICT_DOUBT = 0.5

#: How much of a required field a missing item takes away.
IMPACT_WEIGHT: dict[MissingImpact, float] = {
    MissingImpact.BLOCKING: 1.0,
    MissingImpact.DEGRADING: 0.5,
}

#: Component values and the overall are rounded to this many decimals, so a replay on
#: another platform can't differ in the last bit of a float.
PRECISION = 6

#: How far a stored value may differ from its recomputation.
TOLERANCE = 1e-6


class ComponentName(StrEnum):
    CLAIM_SUPPORT = "claim_support"
    SOURCE_RELIABILITY = "source_reliability"
    AGREEMENT = "agreement"
    CONFLICT = "conflict"
    COMPLETENESS = "completeness"
    POLICY_FLAGS = "policy_flags"


#: Default exponents. Claim support, agreement, conflicts and completeness count fully.
#: Source reliability counts half: it rests entirely on hand-set priors, and the
#: evidence-based components already depend on them. Flags count half: they are soft by
#: definition. Uncalibrated; a later phase fits them to outcomes.
DEFAULT_WEIGHTS: dict[ComponentName, float] = {
    ComponentName.CLAIM_SUPPORT: 1.0,
    ComponentName.SOURCE_RELIABILITY: 0.5,
    ComponentName.AGREEMENT: 1.0,
    ComponentName.CONFLICT: 1.0,
    ComponentName.COMPLETENESS: 1.0,
    ComponentName.POLICY_FLAGS: 0.5,
}


class SampleMismatchError(ValueError):
    """A self-consistency sample is not a re-run of the same agent on the same task."""


class ConsistencySample(Contract):
    """One re-run of the agent on the same task, as the auditor received it."""

    proposal_id: ProposalId
    proposal_hash: ContentHash
    proposed_decision: Decision


class SelfConsistency(Contract):
    """Re-runs of the agent (sampled at temperature > 0) submitted with the proposal.

    The auditor only counts decisions. It cannot tell a genuine re-run from a copy, so
    byte-identical samples, and samples identical to the proposal, count once at most.
    """

    samples: tuple[ConsistencySample, ...] = Field(min_length=1)

    @classmethod
    def from_proposals(
        cls, proposal: DecisionProposal, samples: Sequence[DecisionProposal]
    ) -> SelfConsistency:
        """Record ``samples``; each must come from the same agent and version, on the
        same task (kind and case)."""
        for s in samples:
            if (s.agent_id, s.agent_version) != (proposal.agent_id, proposal.agent_version):
                raise SampleMismatchError(
                    f"sample {s.id} is from {s.agent_id}@{s.agent_version}, "
                    f"not {proposal.agent_id}@{proposal.agent_version}"
                )
            if (s.task.kind, s.task.case_id) != (proposal.task.kind, proposal.task.case_id):
                raise SampleMismatchError(
                    f"sample {s.id} is about {s.task.kind}/{s.task.case_id}, "
                    f"not {proposal.task.kind}/{proposal.task.case_id}"
                )
        return cls(
            samples=tuple(
                ConsistencySample(
                    proposal_id=s.id,
                    proposal_hash=s.content_hash(),
                    proposed_decision=s.proposed_decision,
                )
                for s in samples
            )
        )

    def distinct(self, proposal_hash: str) -> tuple[ConsistencySample, ...]:
        """Samples that count: first of each content hash, none equal to the proposal."""
        seen = {proposal_hash}
        out = []
        for s in self.samples:
            if s.proposal_hash not in seen:
                seen.add(s.proposal_hash)
                out.append(s)
        return tuple(out)

    @property
    def hashes(self) -> tuple[str, ...]:
        return tuple(s.proposal_hash for s in self.samples)


# ---------------------------------------------------------------------- components


def _component(
    name: ComponentName,
    value: float,
    weights: Mapping[str, float],
    explanation: str,
    refs: Iterable[str] = (),
) -> ConfidenceComponent:
    return ConfidenceComponent(
        name=name.value,
        value=min(1.0, max(0.0, round(value, PRECISION))),
        weight=weights.get(name.value, DEFAULT_WEIGHTS[name]),
        explanation=explanation,
        refs=tuple(dict.fromkeys(refs)),
    )


def _claim_support(
    proposal: DecisionProposal, verifications: Mapping[str, ClaimVerification]
) -> tuple[float, str, list[str]]:
    claims = proposal.claims
    if not claims:
        return 0.0, "The proposal makes no claims, so nothing it rests on could be checked.", []
    counts = {"det": 0, "llm": 0, "contradicted": 0, "unsupported": 0}
    credit = 0.0
    doubted: list[str] = []
    for c in claims:
        v = verifications.get(c.id)
        if v is not None and v.status is VerificationStatus.SUPPORTED:
            if v.layer is VerificationLayer.DETERMINISTIC:
                counts["det"] += 1
                credit += 1.0
                continue
            counts["llm"] += 1
            credit += LLM_SUPPORT_CREDIT
        elif v is not None and v.status is VerificationStatus.CONTRADICTED:
            counts["contradicted"] += 1
        else:
            counts["unsupported"] += 1
        if v is not None:
            doubted.append(v.id)
    text = (
        f"{counts['det']} of {len(claims)} agent claim(s) supported by deterministic checks, "
        f"{counts['llm']} by the LLM layer only (credit {LLM_SUPPORT_CREDIT:g} each), "
        f"{counts['contradicted']} contradicted, {counts['unsupported']} unsupported."
    )
    return credit / len(claims), text, doubted


def _source_reliability(
    proposal: DecisionProposal,
    observations: Sequence[Claim],
    verifications: Mapping[str, ClaimVerification],
    evidence: Sequence[Evidence],
    sources: Sequence[Source],
    reliability: Mapping[str, float],
) -> tuple[float, str, list[str]]:
    supported = [
        c
        for c in proposal.claims
        if (v := verifications.get(c.id)) is not None and v.status is VerificationStatus.SUPPORTED
    ]
    if not supported:
        return 0.0, "No agent claim is supported, so no evidence stands behind the proposal.", []
    claims = {c.id: c for c in (*proposal.claims, *observations)}
    source_of = {e.id: e.provenance.source_id for e in evidence}
    type_of = {s.id: s.source_type for s in sources}
    used: set[str] = set()
    per_claim: list[float] = []
    for c in supported:
        bases = claim_bases(c.id, claims, verifications, source_of)
        used |= {s for b in bases for s in b}
        wrong = math.prod(
            1.0 - math.prod(reliability[type_of[s]] for s in sorted(b)) for b in bases
        )
        per_claim.append(1.0 - wrong if bases else 0.0)
    types = sorted({type_of[s] for s in used})
    text = (
        f"{len(supported)} supported agent claim(s) rest on {len(used)} source(s) ("
        + (", ".join(f"{t} {reliability[t]:.2f}" for t in types) or "none")
        + "); a claim with several independent bases is wrong only if all are. "
        "Reliabilities are hand-set prior means, not learned values."
    )
    return sum(per_claim) / len(per_claim), text, sorted(used)


def _agreement(proposal: DecisionProposal, consistency: SelfConsistency) -> tuple[float, str]:
    counted = consistency.distinct(proposal.content_hash())
    n = len(counted)
    k = sum(s.proposed_decision is proposal.proposed_decision for s in counted)
    ignored = len(consistency.samples) - n
    text = (
        f"{k} of {n} distinct re-run(s) of the agent also proposed "
        f"{proposal.proposed_decision.value}; with the original, {k + 1} of {n + 1} runs agree. "
        "This measures the agent's stability, not its correctness."
        + (f" {ignored} duplicate sample(s) ignored." if ignored else "")
    )
    return (k + 1) / (n + 1), text


def _conflict(conflicts: Sequence[Conflict]) -> tuple[float, str, list[str]]:
    if not conflicts:
        return 1.0, "No conflicting evidence.", []
    factor = 1.0
    parts = []
    for c in conflicts:
        if c.sides:
            doubt = 1.0 - c.sides[0].share
        else:
            doubt = 0.0 if c.resolved else UNWEIGHED_CONFLICT_DOUBT
        factor *= 1.0 - c.severity * doubt
        state = "resolved" if c.resolved else "unresolved"
        parts.append(f"{'/'.join(c.fields)} ({state}, doubt {doubt:.2f}, severity {c.severity:g})")
    text = f"{len(conflicts)} conflict(s): " + "; ".join(parts) + "."
    return factor, text, [c.id for c in conflicts]


def _completeness(
    policy_rules: Sequence[BasePolicyRule], missing_info: Sequence[MissingInfo]
) -> tuple[float, str, list[str]]:
    required = {f for r in policy_rules for f in r.reads}
    universe = required | {m.field for m in missing_info}
    if not universe:
        return 1.0, "The policy requires no fields.", []
    lost = sum(IMPACT_WEIGHT[m.impact] for m in missing_info)
    blocking = sum(m.impact is MissingImpact.BLOCKING for m in missing_info)
    text = (
        f"{len(missing_info)} of {len(universe)} needed field(s) not established "
        f"({blocking} blocking, {len(missing_info) - blocking} degrading)."
    )
    return 1.0 - lost / len(universe), text, [m.id for m in missing_info]


def _policy_flags(policy_results: Sequence[PolicyResult]) -> tuple[float, str, list[str]]:
    if not policy_results:
        return 1.0, "No policy rules were evaluated.", []
    flagged = [
        pr
        for pr in policy_results
        if pr.status is PolicyStatus.FAIL and pr.effect is RuleEffect.FLAG
    ]
    text = f"{len(flagged)} of {len(policy_results)} rule(s) failed with a FLAG effect."
    return 1.0 - len(flagged) / len(policy_results), text, [pr.id for pr in flagged]


def score_components(
    *,
    proposal: DecisionProposal,
    observations: Sequence[Claim],
    verifications: Sequence[ClaimVerification],
    evidence: Sequence[Evidence],
    sources: Sequence[Source],
    conflicts: Sequence[Conflict],
    policy_rules: Sequence[BasePolicyRule],
    policy_results: Sequence[PolicyResult],
    missing_info: Sequence[MissingInfo],
    self_consistency: SelfConsistency | None,
    reliability: Mapping[str, float],
    weights: Mapping[str, float],
) -> tuple[ConfidenceComponent, ...]:
    """The components of method ``evidence_product_v1``, in a fixed order.

    ``reliability`` maps every source type of ``sources`` to its reliability; ``weights``
    maps component names to exponents (missing names get ``DEFAULT_WEIGHTS``).
    """
    by_claim = {v.claim_id: v for v in verifications}
    n = ComponentName
    value, text, refs = _claim_support(proposal, by_claim)
    out = [_component(n.CLAIM_SUPPORT, value, weights, text, refs)]
    value, text, refs = _source_reliability(
        proposal, observations, by_claim, evidence, sources, reliability
    )
    out.append(_component(n.SOURCE_RELIABILITY, value, weights, text, refs))
    if self_consistency is not None:
        value, text = _agreement(proposal, self_consistency)
        out.append(_component(n.AGREEMENT, value, weights, text))
    value, text, refs = _conflict(conflicts)
    out.append(_component(n.CONFLICT, value, weights, text, refs))
    value, text, refs = _completeness(policy_rules, missing_info)
    out.append(_component(n.COMPLETENESS, value, weights, text, refs))
    value, text, refs = _policy_flags(policy_results)
    out.append(_component(n.POLICY_FLAGS, value, weights, text, refs))
    return tuple(out)


def combine(components: Iterable[ConfidenceComponent]) -> float:
    """The weighted product ``prod(value ** weight)``, rounded to ``PRECISION``."""
    return round(math.prod(c.value**c.weight for c in components), PRECISION)


def score_confidence(
    *,
    proposal: DecisionProposal,
    observations: Sequence[Claim],
    verifications: Sequence[ClaimVerification],
    evidence: Sequence[Evidence],
    sources: Sequence[Source],
    conflicts: Sequence[Conflict],
    policy_rules: Sequence[BasePolicyRule],
    policy_results: Sequence[PolicyResult],
    missing_info: Sequence[MissingInfo],
    self_consistency: SelfConsistency | None,
    reliability: Mapping[str, float],
    weights: Mapping[str, float],
    escalation_threshold: float,
) -> ConfidenceBreakdown:
    """The full, uncalibrated breakdown (see the module docstring for every formula)."""
    components = score_components(
        proposal=proposal,
        observations=observations,
        verifications=verifications,
        evidence=evidence,
        sources=sources,
        conflicts=conflicts,
        policy_rules=policy_rules,
        policy_results=policy_results,
        missing_info=missing_info,
        self_consistency=self_consistency,
        reliability=reliability,
        weights=weights,
    )
    return ConfidenceBreakdown(
        overall=combine(components),
        method=METHOD,
        components=components,
        escalation_threshold=escalation_threshold,
        source_reliability=dict(sorted(reliability.items())),
        calibration=CalibrationStatus.UNCALIBRATED,
    )
