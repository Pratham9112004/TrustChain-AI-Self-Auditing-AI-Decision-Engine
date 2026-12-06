"""Inputs for the confidence scorer, built as contracts so each test changes one thing.

The baseline case: two agent claims, each SUPPORTED deterministically by its own
observation on its own source (a ``doc`` at 0.8 and a ``db`` at 0.6), two threshold rules
that pass, no conflicts, nothing missing. Every component is then 1.0 except source
reliability, so a change in any one of them shows up in the overall score.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from core.contracts import (
    Claim,
    ClaimVerification,
    ConfidenceBreakdown,
    Conflict,
    ConflictResolution,
    ConflictSide,
    DecisionProposal,
    Evidence,
    EvidenceQuote,
    MissingInfo,
    PolicyResult,
    Provenance,
    Rationale,
    SelfConsistency,
    Source,
    Task,
    ThresholdRule,
    content_hash,
    score_confidence,
)

T0 = datetime(2026, 12, 1, tzinfo=UTC)
FIELDS = {"a": "x.a", "b": "x.b"}
TYPES = {"a": "doc", "b": "db"}


def source(key: str) -> Source:
    return Source(
        id=f"src_{key}",
        source_type=TYPES.get(key, key),
        case_id="C-1",
        received_at=T0,
        content_hash=content_hash(f"raw {key}"),
    )


def evidence(key: str, source_key: str | None = None) -> Evidence:
    content = f"value: {key}"
    return Evidence(
        id=f"ev_{key}",
        content=content,
        content_hash=content_hash(content),
        provenance=Provenance(
            source_id=f"src_{source_key or key}",
            locator=f"field:{key}",
            extraction_method="structured_field",
            extractor="test",
            extractor_version="1.0.0",
            extracted_at=T0,
        ),
    )


def agent_claim(key: str, *evidence_ids: str) -> Claim:
    return Claim(
        id=f"clm_{key}",
        field=FIELDS.get(key, f"x.{key}"),
        value=1,
        evidence_ids=evidence_ids or (f"ev_{key}",),
    )


def observation(key: str) -> Claim:
    field_path = FIELDS.get(key, f"x.{key}")
    return Claim(id=f"obs_{key}", field=field_path, value=1, evidence_ids=(f"ev_{key}",))


def supported(key: str, *, observations: tuple[str, ...] | None = None) -> ClaimVerification:
    return ClaimVerification(
        id=f"cv_{key}",
        claim_id=f"clm_{key}",
        status="supported",
        layer="deterministic",
        observation_ids=observations if observations is not None else (f"obs_{key}",),
        checked_evidence_ids=(f"ev_{key}",),
        method="field_map_match",
        method_version="1.0.0",
        explanation="matches",
    )


def llm_supported(key: str) -> ClaimVerification:
    ev = evidence(key)
    return ClaimVerification(
        id=f"cv_{key}",
        claim_id=f"clm_{key}",
        status="supported",
        layer="llm",
        citations=(EvidenceQuote(evidence_id=ev.id, start=0, end=5, quote=ev.content[:5]),),
        checked_evidence_ids=(ev.id,),
        method="llm_entailment",
        method_version="1.0.0",
        explanation="entailed",
    )


def unsupported(key: str) -> ClaimVerification:
    return ClaimVerification(
        id=f"cv_{key}",
        claim_id=f"clm_{key}",
        status="unsupported",
        reason="citation_silent",
        layer="deterministic",
        checked_evidence_ids=(f"ev_{key}",),
        method="field_map_match",
        method_version="1.0.0",
        explanation="silent",
    )


def contradicted(key: str) -> ClaimVerification:
    return replace_verification(supported(key), status="contradicted")


def replace_verification(v: ClaimVerification, **changes: Any) -> ClaimVerification:
    return ClaimVerification.model_validate({**v.model_dump(), **changes})


def rule(key: str) -> ThresholdRule:
    return ThresholdRule(
        id=f"rule_{key}",
        version="1.0.0",
        description=f"{key} must not exceed 10.",
        field=FIELDS.get(key, f"x.{key}"),
        operator="le",
        operand=10,
        severity="soft",
        on_fail="flag",
        on_missing="flag",
    )


def passed(key: str) -> PolicyResult:
    return PolicyResult(id=f"pr_{key}", rule_id=f"rule_{key}", rule_version="1.0.0", status="pass")


def flagged(key: str) -> PolicyResult:
    return PolicyResult(
        id=f"pr_{key}", rule_id=f"rule_{key}", rule_version="1.0.0", status="fail", effect="flag"
    )


def conflict(
    weights: tuple[float, float] = (1.0, 0.0),
    *,
    severity: float = 1.0,
    min_margin: float = 0.5,
    cid: str = "cf_a",
) -> Conflict:
    """A two-sided value mismatch on x.a whose shares are the softmax of ``weights``."""
    top = max(weights)
    exps = [math.exp(w - top) for w in weights]
    shares = [e / sum(exps) for e in exps]
    sides = (
        ConflictSide(claim_ids=("obs_a",), value=1, weight=weights[0], share=shares[0]),
        ConflictSide(claim_ids=("obs_a2",), value=2, weight=weights[1], share=shares[1]),
    )
    resolved = shares[0] - shares[1] >= min_margin and shares[0] > shares[1]
    return Conflict(
        id=cid,
        kind="value_mismatch",
        fields=("x.a",),
        claim_ids=("obs_a", "obs_a2"),
        severity=severity,
        description="disagree",
        sides=sides,
        min_margin=min_margin,
        resolution=ConflictResolution(
            method="reliability_vote_v1", chosen_claim_id="obs_a", rationale="stronger"
        )
        if resolved
        else None,
    )


def missing(key: str, impact: str = "blocking") -> MissingInfo:
    return MissingInfo(
        id=f"mi_{key}",
        field=FIELDS.get(key, f"x.{key}"),
        reason="absent",
        impact=impact,
        description=f"{key} is missing",
    )


def proposal(
    claims: tuple[Claim, ...], decision: str = "approve", pid: str = "prop_1", **kw: Any
) -> DecisionProposal:
    return DecisionProposal(
        id=pid,
        agent_id="test-agent",
        agent_version="1.0.0",
        task=Task(kind="demo", case_id="C-1"),
        proposed_decision=decision,
        claims=claims,
        evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
        rationale=Rationale(text="test"),
        submitted_at=T0,
        **kw,
    )


@dataclass(frozen=True)
class Case:
    proposal: DecisionProposal = field(
        default_factory=lambda: proposal((agent_claim("a"), agent_claim("b")))
    )
    observations: tuple[Claim, ...] = (observation("a"), observation("b"))
    verifications: tuple[ClaimVerification, ...] = (supported("a"), supported("b"))
    evidence: tuple[Evidence, ...] = (evidence("a"), evidence("b"))
    sources: tuple[Source, ...] = (source("a"), source("b"))
    conflicts: tuple[Conflict, ...] = ()
    policy_rules: tuple[ThresholdRule, ...] = (rule("a"), rule("b"))
    policy_results: tuple[PolicyResult, ...] = (passed("a"), passed("b"))
    missing_info: tuple[MissingInfo, ...] = ()
    self_consistency: SelfConsistency | None = None
    reliability: dict[str, float] = field(default_factory=lambda: {"doc": 0.8, "db": 0.6})
    weights: dict[str, float] = field(default_factory=dict)
    escalation_threshold: float = 0.5

    def but(self, **changes: Any) -> Case:
        return replace(self, **changes)

    def score(self) -> ConfidenceBreakdown:
        return score_confidence(
            proposal=self.proposal,
            observations=self.observations,
            verifications=self.verifications,
            evidence=self.evidence,
            sources=self.sources,
            conflicts=self.conflicts,
            policy_rules=self.policy_rules,
            policy_results=self.policy_results,
            missing_info=self.missing_info,
            self_consistency=self.self_consistency,
            reliability=self.reliability,
            weights=self.weights,
            escalation_threshold=self.escalation_threshold,
        )


def component(breakdown: ConfidenceBreakdown, name: str) -> float:
    return next(c.value for c in breakdown.components if c.name == name)


def values(breakdown: ConfidenceBreakdown) -> dict[str, float]:
    return {c.name: c.value for c in breakdown.components}
