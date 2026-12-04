"""Randomized invariant tests: many generated worlds and proposals, one independent oracle.

The generator is seeded (stdlib ``random``), so every run checks the same cases and a
failure names its seed. The oracle below re-derives what the audit must contain directly
from the generated data, without calling engine code, so it can't share the engine's bugs.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import jsonschema
import pytest

from core.contracts import (
    AuditedDecision,
    Claim,
    ConfidenceBreakdown,
    ConfidenceComponent,
    Decision,
    DecisionProposal,
    PolicyRule,
    Rationale,
    StepKind,
    Task,
    ToolCall,
    VerificationStatus,
)
from core.engine import AuditPipeline, InMemoryEvidenceStore, StageOutput
from core.engine.stages import StubConfidence, default_stages
from tests.engine.builders import T0, evidence, fixed_clock, source

SEEDS = range(300)
CASE = "C-1"
SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "docs/schemas/audit_trace.schema.json").read_text(
        encoding="utf-8"
    )
)
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)  # built once; validate() rebuilds it


@dataclass
class World:
    store: InMemoryEvidenceStore
    visible_sources: set[str]
    visible_evidence: dict[str, str]  # evidence id -> source id (resolvable in CASE)
    rules: tuple[PolicyRule, ...]
    proposal: DecisionProposal


def pick(rng: random.Random, pool: list[str], most: int) -> list[str]:
    """A random sample of 0..most distinct items from ``pool``."""
    return rng.sample(pool, k=rng.randint(0, min(most, len(pool))))


def make_world(seed: int) -> World:
    rng = random.Random(seed)
    store = InMemoryEvidenceStore()
    visible_sources: set[str] = set()
    visible_evidence: dict[str, str] = {}
    all_evidence: list[str] = []
    all_sources: list[str] = []
    for i in range(rng.randint(0, 5)):
        case = rng.choice([CASE, CASE, "C-2", None])
        sid = f"src_{i}"
        store.add_source(source(sid, case_id=case))
        all_sources.append(sid)
        if case in (CASE, None):
            visible_sources.add(sid)
        for j in range(rng.randint(0, 3)):
            eid = f"ev_{i}_{j}"
            store.add_evidence(evidence(eid, sid, content=f"value {i}.{j}"))
            all_evidence.append(eid)
            if case in (CASE, None):
                visible_evidence[eid] = sid

    ghosts = [f"ev_ghost_{k}" for k in range(3)]
    citable = all_evidence + ghosts
    claims: list[Claim] = []
    for k in range(rng.randint(0, 6)):
        if claims and rng.random() < 0.25:
            parents = rng.sample([c.id for c in claims], k=rng.randint(1, len(claims)))
            claims.append(
                Claim(
                    id=f"clm_{k}",
                    field=f"x.f{k}",
                    value=k,
                    derived_from=tuple(parents),
                    derivation="combine_v1",
                )
            )
        else:
            cited = pick(rng, citable, 3)
            claims.append(Claim(id=f"clm_{k}", field=f"x.f{k}", value=k, evidence_ids=cited))

    refs = {e for c in claims for e in c.evidence_ids}
    refs |= set(pick(rng, citable, 2))

    rules = tuple(
        PolicyRule(
            id=f"rule_{r}",
            version="1.0.0",
            description="generated",
            field=f"x.f{r}",
            operator="ge",
            operand=0,
            severity="hard",
            on_fail="deny",
            on_missing=rng.choice(["deny", "escalate", "flag"]),
        )
        for r in range(rng.randint(0, 3))
    )
    rule_pool = [r.id for r in rules] + ["rule_unknown"]
    tool_calls = tuple(
        ToolCall(
            id=f"tc_{t}",
            tool="fetch",
            called_at=T0,
            status="ok",
            result_source_ids=tuple(pick(rng, [*all_sources, "src_ghost"], 2)),
        )
        for t in range(rng.randint(0, 2))
    )
    local = [c.id for c in claims] + [t.id for t in tool_calls]
    cites = pick(rng, local + rule_pool + sorted(refs), 4)

    proposal = DecisionProposal(
        id=f"prop_{seed}",
        agent_id="random-agent",
        agent_version="1.0.0",
        task=Task(kind="random", case_id=CASE),
        proposed_decision=rng.choice(list(Decision)),
        claims=tuple(claims),
        evidence_refs=tuple(sorted(refs)),
        tool_calls=tool_calls,
        rationale=Rationale(text="generated", cited_ids=tuple(cites)),
        submitted_at=T0,
    )
    return World(store, visible_sources, visible_evidence, rules, proposal)


# ---------------------------------------------------------------------- the oracle


def oracle_unresolved(w: World) -> tuple[str, ...]:
    p = w.proposal
    local = {p.id, *(c.id for c in p.claims), *(t.id for t in p.tool_calls)}
    referenced = set(p.evidence_refs) | set(p.rationale.cited_ids)
    referenced |= {e for c in p.claims for e in c.evidence_ids}
    referenced |= {s for t in p.tool_calls for s in t.result_source_ids}
    resolvable = set(w.visible_evidence) | w.visible_sources | {r.id for r in w.rules}
    return tuple(sorted(referenced - local - resolvable))


def oracle_sources(w: World) -> list[str]:
    p = w.proposal
    referenced = set(p.evidence_refs) | set(p.rationale.cited_ids)
    referenced |= {s for t in p.tool_calls for s in t.result_source_ids}
    out = {w.visible_evidence[e] for e in referenced if e in w.visible_evidence}
    out |= {s for s in referenced if s in w.visible_sources}
    return sorted(out)


class Confident:
    """Test-only confidence stage, so the generated cases reach APPROVE and DENY too."""

    name: ClassVar[str] = "test_confident"
    version: ClassVar[str] = "1"
    step_kind: ClassVar[StepKind | None] = StepKind.ASSESS_CONFIDENCE
    writes: ClassVar[frozenset[str]] = frozenset({"confidence"})

    def run(self, ctx):
        return StageOutput(
            summary="test",
            updates={
                "confidence": ConfidenceBreakdown(
                    overall=0.9,
                    method="test",
                    components=(
                        ConfidenceComponent(name="t", value=0.9, weight=1, explanation="t"),
                    ),
                    escalation_threshold=0.5,
                )
            },
        )


def run(w: World, confident: bool = False) -> AuditedDecision:
    stages = default_stages()
    if confident:
        stages = [Confident() if isinstance(s, StubConfidence) else s for s in stages]
    return AuditPipeline(stages, w.store, policy_rules=w.rules, clock=fixed_clock).audit(w.proposal)


# ---------------------------------------------------------------------- invariants


@pytest.mark.parametrize("seed", SEEDS)
def test_skeleton_invariants_hold_for_generated_cases(seed):
    w = make_world(seed)
    result = run(w)
    t = result.trace
    p = w.proposal

    # structure: schema-valid, round-trips, fixed step order
    VALIDATOR.validate(json.loads(t.model_dump_json()))
    assert AuditedDecision.model_validate_json(result.model_dump_json()) == result
    assert [s.kind for s in t.steps][-1] is StepKind.DECIDE

    # resolution matches the oracle exactly
    assert t.unresolved_refs == oracle_unresolved(w)
    assert [s.id for s in t.sources] == oracle_sources(w)
    assert all(e.id in w.visible_evidence for e in t.evidence)

    # one verification per claim; ungrounded exactly when nothing it cites resolved
    assert sorted(v.claim_id for v in t.verifications) == sorted(c.id for c in p.claims)
    for c in p.claims:
        v = t.verification_of(c.id)
        ungrounded = not c.derived_from and not set(c.evidence_ids) & set(w.visible_evidence)
        assert (v.status is VerificationStatus.UNGROUNDED) == ungrounded, (seed, c.id)
        assert v.status is not VerificationStatus.SUPPORTED

    # one policy result per rule; the skeleton can never approve
    assert sorted(r.rule_id for r in t.policy_results) == sorted(r.id for r in w.rules)
    assert result.decision is Decision.ESCALATE_TO_HUMAN

    # replay: a second audit is identical apart from run metadata
    assert run(w).trace.replay_view() == t.replay_view()


@pytest.mark.parametrize("seed", SEEDS)
def test_decision_rule_with_real_confidence(seed):
    """With confidence above the threshold, the only blockers are findings."""
    w = make_world(seed)
    result = run(w, confident=True)
    expected_blockers = len(oracle_unresolved(w)) + sum(r.on_missing != "flag" for r in w.rules)
    assert len(result.verdict.blockers) == expected_blockers
    if expected_blockers:
        assert result.decision is Decision.ESCALATE_TO_HUMAN
    else:
        assert result.decision is w.proposal.proposed_decision


def test_generated_cases_cover_every_branch_of_interest():
    """Guard against a generator that silently stops producing interesting cases."""
    seen: set[str] = set()
    for seed in SEEDS:
        w = make_world(seed)
        r = run(w, confident=True)
        seen.add(f"decision:{r.decision.value}")
        seen |= {f"status:{v.status.value}" for v in r.trace.verifications}
        seen.add(f"unresolved:{bool(r.trace.unresolved_refs)}")
        seen |= {f"effect:{pr.effect}" for pr in r.trace.policy_results}
        seen |= {f"shared:{s.case_id is None}" for s in r.trace.sources}
        seen.add(f"tool_calls:{bool(w.proposal.tool_calls)}")
    assert seen >= {
        "decision:approve",
        "decision:deny",
        "decision:escalate_to_human",
        "status:ungrounded",
        "status:insufficient",
        "unresolved:True",
        "unresolved:False",
        "effect:deny",
        "effect:escalate",
        "effect:flag",
        "shared:True",
        "shared:False",
        "tool_calls:True",
    }
