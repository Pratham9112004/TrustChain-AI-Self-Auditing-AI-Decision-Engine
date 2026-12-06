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

import jsonschema
import pytest

from core.contracts import (
    AuditedDecision,
    BlockerCode,
    Claim,
    Decision,
    DecisionProposal,
    MissingReason,
    PolicyRule,
    PolicyStatus,
    Rationale,
    StepKind,
    Task,
    ThresholdRule,
    ToolCall,
    UnsupportedReason,
    VerdictCode,
    VerificationStatus,
)
from core.engine import AuditPipeline, InMemoryEvidenceStore
from core.engine.stages import default_stages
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
    case_evidence: dict[str, str]  # evidence id -> source id (owned by CASE: the case file)
    figures: dict[str, float | None]  # evidence id -> the one number its text holds, if any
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
    case_evidence: dict[str, str] = {}
    figures: dict[str, float | None] = {}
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
            silent = j == 2  # some excerpts hold no figure at all
            store.add_evidence(
                evidence(eid, sid, content="no figure here" if silent else f"value {i}.{j}")
            )
            figures[eid] = None if silent else float(f"{i}.{j}")
            all_evidence.append(eid)
            if case in (CASE, None):
                visible_evidence[eid] = sid
            if case == CASE:
                case_evidence[eid] = sid

    # a "clean" world references only what resolves and has no blocking rules, so the
    # generated cases also reach decisions with no blockers at all
    clean = rng.random() < 0.2
    ghosts = [f"ev_ghost_{k}" for k in range(3)]
    citable = sorted(visible_evidence) if clean else all_evidence + ghosts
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
            value: float = k
            if cited and rng.random() < 0.6 and (fig := figures.get(cited[0])) is not None:
                cited, value = cited[:1], fig  # a claim that may well be true
            claims.append(Claim(id=f"clm_{k}", field=f"x.f{k}", value=value, evidence_ids=cited))

    refs = {e for c in claims for e in c.evidence_ids}
    refs |= set(pick(rng, citable, 2))

    rules = tuple(
        ThresholdRule(
            id=f"rule_{r}",
            version="1.0.0",
            description="generated",
            field=f"x.f{r}",
            operator="ge",
            operand=0,
            severity="hard",
            on_fail="deny",
            on_missing=rng.choice(["flag"] if clean else ["deny", "escalate", "flag"]),
        )
        for r in range(rng.randint(0, 3))
    )
    rule_pool = [r.id for r in rules] + ([] if clean else ["rule_unknown"])
    tool_calls = tuple(
        ToolCall(
            id=f"tc_{t}",
            tool="fetch",
            called_at=T0,
            status="ok",
            result_source_ids=tuple(
                pick(rng, sorted(visible_sources) if clean else [*all_sources, "src_ghost"], 2)
            ),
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
    return World(store, visible_sources, visible_evidence, case_evidence, figures, rules, proposal)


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
    out |= set(w.case_evidence.values())  # the swept case file
    return sorted(out)


def oracle_evidence(w: World) -> list[str]:
    p = w.proposal
    referenced = set(p.evidence_refs) | set(p.rationale.cited_ids)
    cited = {e for e in referenced if e in w.visible_evidence}
    return sorted(cited | set(w.case_evidence))


def oracle_verification(w: World, c: Claim) -> tuple[VerificationStatus, UnsupportedReason | None]:
    """No pack covers task kind 'random', so the verifier can only parse the cited text."""
    if c.derived_from:
        return VerificationStatus.UNSUPPORTED, UnsupportedReason.DERIVATION_UNKNOWN
    cited = [e for e in c.evidence_ids if e in w.visible_evidence]
    if not cited:
        return VerificationStatus.UNSUPPORTED, UnsupportedReason.NO_RESOLVABLE_CITATION
    found = [n for e in cited if (n := w.figures[e]) is not None]
    if any(n != c.value for n in found):
        return VerificationStatus.CONTRADICTED, None  # a disagreeing citation is never outvoted
    if found:
        return VerificationStatus.SUPPORTED, None
    return VerificationStatus.UNSUPPORTED, UnsupportedReason.CITATION_SILENT


def oracle_policy(w: World, rule: PolicyRule) -> PolicyStatus:
    """Generated rules read ``x.f<r> ge 0``. Without a pack the only usable claims are the
    SUPPORTED agent claims; generated values are never negative, so a rule passes exactly
    when the claim about its field is supported, and is not evaluable otherwise."""
    supported = {
        c.field
        for c in w.proposal.claims
        if oracle_verification(w, c)[0] is VerificationStatus.SUPPORTED
    }
    return PolicyStatus.PASS if rule.field in supported else PolicyStatus.NOT_EVALUABLE


def oracle_missing(w: World) -> dict[str, MissingReason]:
    """Each not-evaluable rule's field is missing: unverified if the agent claimed it."""
    claimed = {c.field for c in w.proposal.claims}
    return {
        r.field: MissingReason.UNVERIFIED if r.field in claimed else MissingReason.ABSENT
        for r in w.rules
        if oracle_policy(w, r) is PolicyStatus.NOT_EVALUABLE
    }


def oracle_policy_blockers(w: World) -> int:
    """A not-evaluable rule with a blocking on_missing blocks twice: its result, and the
    missing item it leaves (which is BLOCKING for exactly that reason)."""
    return 2 * sum(
        oracle_policy(w, r) is PolicyStatus.NOT_EVALUABLE and r.on_missing != "flag"
        for r in w.rules
    )


def oracle_warnings(w: World) -> int:
    """Unsupported claims warn; a not-evaluable rule that only flags warns twice: its
    result (POLICY_FLAG) and the DEGRADING missing item it leaves."""
    unsupported = sum(
        oracle_verification(w, c)[0] is VerificationStatus.UNSUPPORTED for c in w.proposal.claims
    )
    flagged = sum(
        oracle_policy(w, r) is PolicyStatus.NOT_EVALUABLE and r.on_missing == "flag"
        for r in w.rules
    )
    return unsupported + 2 * flagged


def oracle_verdict(blockers: int, warnings: int) -> VerdictCode:
    """Generated rules never FAIL, so nothing can BLOCK."""
    if blockers:
        return VerdictCode.ESCALATE_TO_HUMAN
    return VerdictCode.ALLOW_WITH_WARNINGS if warnings else VerdictCode.ALLOW


def run(w: World, confident: bool = False) -> AuditedDecision:
    # A zero threshold never raises LOW_CONFIDENCE, so the generated cases reach APPROVE and
    # DENY too; the real scorer still runs and the trace still recomputes it.
    stages = default_stages(escalation_threshold=0.0 if confident else 0.5)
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
    assert [e.id for e in t.evidence] == oracle_evidence(w)

    # one verification per claim, with exactly the status and reason the oracle derives;
    # every quote is verbatim text of evidence the claim cites
    assert sorted(v.claim_id for v in t.verifications) == sorted(c.id for c in p.claims)
    contents = {e.id: e.content for e in t.evidence}
    for c in p.claims:
        v = t.verification_of(c.id)
        assert (v.status, v.reason) == oracle_verification(w, c), (seed, c.id)
        for q in v.citations:
            assert q.evidence_id in c.evidence_ids
            assert contents[q.evidence_id][q.start : q.end] == q.quote
    assert t.omissions == ()  # no pack, so nothing is known to be material

    # one policy result per rule, with the oracle's status; no two usable claims share a
    # field, so nothing conflicts; the missing items are the oracle's, ranked 1..n
    assert sorted(r.rule_id for r in t.policy_results) == sorted(r.id for r in w.rules)
    results = {r.rule_id: r for r in t.policy_results}
    for r in w.rules:
        assert results[r.id].status is oracle_policy(w, r), (seed, r.id)
    assert t.conflicts == ()
    assert {m.field: m.reason for m in t.missing_info} == oracle_missing(w)
    assert [m.rank for m in t.missing_info] == list(range(1, len(t.missing_info) + 1))

    # confidence: claim support matches the oracle's own count (no LLM layer here), the
    # score is labelled uncalibrated, and LOW_CONFIDENCE blocks exactly below threshold
    conf = result.trace.verdict.confidence
    support = next(c for c in conf.components if c.name == "claim_support")
    supported = sum(oracle_verification(w, c)[0] is VerificationStatus.SUPPORTED for c in p.claims)
    assert support.value == pytest.approx(supported / len(p.claims) if p.claims else 0.0, abs=1e-6)
    assert not conf.is_probability
    low = any(b.code is BlockerCode.LOW_CONFIDENCE for b in result.trace.verdict.blockers)
    assert low is conf.below_threshold
    vd = result.trace.verdict
    assert len(vd.warnings) == oracle_warnings(w)
    assert result.verdict is oracle_verdict(len(vd.blockers), len(vd.warnings))
    assert result.proposed_decision is p.proposed_decision

    # replay: a second audit is identical apart from run metadata
    assert run(w).trace.replay_view() == t.replay_view()


@pytest.mark.parametrize("seed", SEEDS)
def test_decision_rule_with_real_confidence(seed):
    """With a zero threshold, the only blockers are findings."""
    w = make_world(seed)
    result = run(w, confident=True)
    contradicted = sum(
        oracle_verification(w, c)[0] is VerificationStatus.CONTRADICTED for c in w.proposal.claims
    )
    expected_blockers = len(oracle_unresolved(w)) + oracle_policy_blockers(w) + contradicted
    assert len(result.trace.verdict.blockers) == expected_blockers
    assert result.verdict is oracle_verdict(expected_blockers, oracle_warnings(w))


def test_generated_cases_cover_every_branch_of_interest():
    """Guard against a generator that silently stops producing interesting cases."""
    seen: set[str] = set()
    for seed in SEEDS:
        w = make_world(seed)
        r = run(w, confident=True)
        seen.add(f"verdict:{r.verdict.value}")
        if r.may_execute:
            seen.add(f"allowed:{r.proposed_decision.value}")
        seen |= {f"reason:{v.reason}" for v in r.trace.verifications}
        seen |= {f"status:{v.status}" for v in r.trace.verifications}
        seen.add(f"unresolved:{bool(r.trace.unresolved_refs)}")
        seen |= {f"effect:{pr.effect}" for pr in r.trace.policy_results}
        seen |= {f"policy:{pr.status}" for pr in r.trace.policy_results}
        seen |= {f"missing:{m.reason}" for m in r.trace.missing_info}
        seen |= {f"shared:{s.case_id is None}" for s in r.trace.sources}
        seen.add(f"tool_calls:{bool(w.proposal.tool_calls)}")
    assert seen >= {
        "verdict:allow",
        "verdict:allow_with_warnings",
        "verdict:escalate_to_human",
        "allowed:approve",
        "allowed:deny",
        "reason:no_resolvable_citation",
        "reason:citation_silent",
        "reason:derivation_unknown",
        "status:supported",
        "status:contradicted",
        "unresolved:True",
        "unresolved:False",
        "effect:deny",
        "effect:escalate",
        "effect:flag",
        "policy:pass",
        "policy:not_evaluable",
        "missing:absent",
        "missing:unverified",
        "shared:True",
        "shared:False",
        "tool_calls:True",
    }
