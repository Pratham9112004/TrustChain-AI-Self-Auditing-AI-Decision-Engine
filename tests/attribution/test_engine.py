"""The attribution engine on a small planted deployment: causes, modes, skips, storage."""

from __future__ import annotations

import pytest

from core.attribution import (
    AttributionConflictError,
    AttributionEngine,
    AttributionError,
    AttributionStore,
    ProductionReference,
    raw_threshold,
)
from core.attribution.engine import mandated
from core.contracts import (
    CalibrationPoint,
    CauseDetail,
    Concern,
    ErrorCategory,
    ProposalMethod,
    ReferenceMode,
)
from core.contracts.calibration import CalibrationSettings
from core.contracts.learning import fit_calibration
from core.ledger import verify_log
from tests.kit import planted as demo
from tests.kit.world import Plant

C = ErrorCategory


@pytest.fixture(scope="module")
def batches(small):
    """Each mode's batch over every judged audit (not stored)."""
    return {
        mode: demo.engine_for(small.world, mode, small.settings).run(save=False)
        for mode in demo.MODES
    }


def found(small, batches, mode: str) -> dict[Plant, object]:
    by = {a.trace_id: a for a in batches[mode].attributions}
    return {p: by.get(t) for p, t in small.planted.items()}


@pytest.mark.parametrize("mode", ["simulator_truth", "production"])
def test_every_planted_cause_is_recovered(small, batches, mode):
    for plant, a in found(small, batches, mode).items():
        assert a is not None, plant
        assert a.primary is not None and a.primary.value == plant.value, (plant, a.causes)


def test_partial_production_cannot_see_a_fact_the_outcome_never_reveals(small, batches):
    got = found(small, batches, "production_partial")
    assert got[Plant.MISSING_EVIDENCE].primary is C.IRREDUCIBLE_NOISE
    assert got[Plant.BAD_EVIDENCE].primary is C.BAD_EVIDENCE


def test_truth_mode_replays_the_agent_and_production_reads_the_trace(small, batches):
    truth = found(small, batches, "simulator_truth")
    prod = found(small, batches, "production")
    agent_t, agent_p = truth[Plant.AGENT_REASONING_ERROR], prod[Plant.AGENT_REASONING_ERROR]
    assert agent_t.proposal_method is ProposalMethod.AGENT_REPLAY
    assert agent_t.proposal_game is not None
    assert agent_t.causes[0].detail is CauseDetail.REFERENCE_DISAGREES
    assert agent_p.proposal_method is ProposalMethod.TRACE_RULES and agent_p.proposal_game is None
    assert agent_p.causes[0].detail is CauseDetail.DECISION_AGAINST_POLICY
    # the auditor blocked the buggy proposal: no regret, only an agent-side cause
    assert agent_t.regret == agent_p.regret == 0.0 and not agent_t.of(Concern.VERDICT)
    # the agent followed its (overstated) evidence: the requirements are blamed, not the agent
    bad = prod[Plant.BAD_EVIDENCE].of(Concern.PROPOSAL)
    assert [c.category for c in bad] == [C.BAD_EVIDENCE]


def test_each_cause_names_what_it_blames(small, batches):
    got = found(small, batches, "simulator_truth")
    bad = got[Plant.BAD_EVIDENCE].causes[0]
    assert bad.source_type == "doc.requirements" and bad.field == "project.monthly_budget"
    assert bad.node_id is not None and bad.node_id.startswith("src_")
    miss = got[Plant.MISSING_EVIDENCE].causes[0]
    assert miss.field == "registry.has_incident"
    conflict = got[Plant.UNRESOLVED_CONFLICT]
    assert conflict.causes[0].node_id.startswith("cf_")
    assert conflict.verdict_correctness.value == "escalated" and conflict.regret == 0.1
    gap = got[Plant.POLICY_GAP]
    assert gap.policy_variant is not None and gap.policy_variant.admissible
    assert gap.policy_variant.rule_id == "rule_service.max_cost_share"
    # tested on every other judged audit: never on the case it explains
    assert gap.policy_variant.history == gap.history_size == len(small.world.loop.records()) - 1


def test_games_are_consistent_with_their_replays(small, batches):
    for a in batches["simulator_truth"].attributions:
        if a.verdict_game is None:
            continue
        assert a.verdict_game.baseline == pytest.approx(a.regret)
        players = {p.id for p in a.verdict_game.players}
        assert {c.player for c in a.of(Concern.VERDICT) if c.player} <= players


def test_right_audits_and_mandated_escalations_are_not_attributed(small, batches):
    b = batches["production"]
    assert b.correct > 0 and b.mandated > 0
    assert b.correct + b.mandated + len(b.attributions) + len(b.skipped) == len(
        small.world.loop.records()
    )
    attributed = {a.trace_id for a in b.attributions}
    engine = demo.engine_for(small.world, "production", small.settings)
    for rec in small.world.loop.records():
        trace = small.world.repo.load_trace(rec.trace_id)
        if mandated(trace) and rec.proposal_correct:
            assert rec.trace_id not in attributed
            assert engine.attribute(rec.trace_id) is None


def test_attributions_are_deterministic(small, batches):
    again = demo.engine_for(small.world, "production", small.settings).run(save=False)
    assert again.attributions == batches["production"].attributions
    # the ID names the history it was made on: more outcomes, a new attribution
    a = again.attributions[0]
    assert a.id == batches["production"].attributions[0].id
    assert len({x.id for x in again.attributions}) == len(again.attributions)


def test_an_audit_without_an_outcome_cannot_be_attributed(small):
    from tests.kit.world import PlantedServiceWorld

    case = PlantedServiceWorld(seed=77).warmup(0)
    trace_id = small.world.audit(case)
    engine = demo.engine_for(small.world, "production", small.settings)
    with pytest.raises(AttributionError, match="no outcome yet"):
        engine.attribute(trace_id)
    # left unjudged: no judged history changes, so the shared deployment stays the same


def test_storing_is_idempotent_logged_and_conflict_checked(small):
    store = AttributionStore(small.world.repo)
    trace_ids = list(small.planted.values())
    engine = AttributionEngine(
        small.world.loop,
        small.world.pipeline_for,
        settings=small.settings,
        reference=ProductionReference(),
        store=store,
        clock=lambda: small.world.clock["t"],
    )
    first = engine.run(trace_ids)
    assert first.stored == len(first.attributions) > 0
    assert engine.run(trace_ids).stored == 0  # identical: stored once
    a = first.attributions[0]
    assert store.for_trace(a.trace_id) == (a,)
    assert set(store.all(ReferenceMode.PRODUCTION)) == set(first.attributions)
    assert store.all(ReferenceMode.SIMULATOR_TRUTH) == ()
    report = verify_log(small.world.db)
    assert report.ok, report.render()
    later = a.model_copy(update={"created_at": a.created_at.replace(year=2030)})
    assert store.add(later) is False  # a repeat made later: the same attribution
    changed = a.model_copy(
        update={"causes": tuple(c.model_copy(update={"explanation": "x"}) for c in a.causes)}
    )
    with pytest.raises(AttributionConflictError):
        store.add(changed)
    dry = AttributionEngine(small.world.loop, small.world.pipeline_for, settings=small.settings)
    assert dry.run(trace_ids).stored == 0  # no store: a dry run


# ---------------------------------------------------------------------- calibrated gate


def _model(points: list[tuple[float, bool]]):
    pts = tuple(
        CalibrationPoint(outcome_id=f"out_{i}", raw=r, correct=c) for i, (r, c) in enumerate(points)
    )
    return fit_calibration(pts, CalibrationSettings(isotonic_min=10_000, shrinkage=0.0))


def test_raw_threshold_inverts_an_increasing_calibration():
    rising = _model([(0.2 + 0.6 * i / 59, i % 3 != 0 or i > 40) for i in range(60)])
    t = raw_threshold(rising, 0.8)
    assert t is not None and 0.0 < t < 1.0
    assert rising.predict(t) >= 0.8 > rising.predict(max(0.0, t - 0.01))


def test_raw_threshold_edges_and_a_decreasing_fit():
    always = _model([(0.2 + 0.6 * i / 59, i % 10 != 0) for i in range(60)])
    assert raw_threshold(always, 0.01) == 0.0
    assert raw_threshold(always, 0.999) == 1.0
    falling = _model([(0.2 + 0.6 * i / 59, i < 40) for i in range(60)])
    assert falling.predict(1.0) < 0.5 < falling.predict(0.0)
    assert raw_threshold(falling, 0.5) is None  # crosses the gate: no raw threshold is the same
    assert raw_threshold(falling, falling.predict(0.0) + 0.01) == 1.0  # below it everywhere
    assert raw_threshold(falling, falling.predict(1.0) - 0.01) == 0.0  # above it everywhere


# ---------------------------------------------------------------------- hooks and skips


def _production(small, hook=None, pipeline_for=None) -> AttributionEngine:
    return AttributionEngine(
        small.world.loop,
        pipeline_for or small.world.pipeline_for,
        settings=small.settings,
        reference=ProductionReference(hook=hook),
        clock=lambda: small.world.clock["t"],
    )


def test_an_audit_replayed_on_the_wrong_pipeline_is_skipped(small):
    from core.engine import InMemoryEvidenceStore, default_pipeline

    bare = default_pipeline(InMemoryEvidenceStore())  # no packs: not what audited them
    trace_id = small.planted[Plant.BAD_EVIDENCE]
    batch = _production(small, pipeline_for=lambda t: bare).run([trace_id], save=False)
    assert not batch.attributions
    (skipped,) = batch.skipped
    assert "not the one that audited it" in skipped.reason


def test_a_production_hook_replays_the_agent_against_the_policy(small):
    from tests.kit.agents import SelectorAgents

    trace_id = small.planted[Plant.AGENT_REASONING_ERROR]
    a = _production(small, hook=SelectorAgents()).attribute(trace_id)
    assert a is not None and a.proposal_method is ProposalMethod.AGENT_REPLAY
    assert a.proposal_game is not None
    # no reference agent in production: the agent player is the agent obeying the policy
    assert a.primary is C.AGENT_REASONING_ERROR
    assert a.causes[0].detail is CauseDetail.DECISION_AGAINST_POLICY


def test_a_hook_that_does_not_reproduce_the_agent_is_not_trusted(small):
    from tests.kit.agents import SelectorAgents

    class Contrary(SelectorAgents):
        def rerun(self, trace, evidence):
            p = super().rerun(trace, evidence)
            flipped = "deny" if p.proposed_decision.value == "approve" else "approve"
            return p.model_copy(update={"proposed_decision": flipped})

    trace_id = small.planted[Plant.AGENT_REASONING_ERROR]
    a = _production(small, hook=Contrary()).attribute(trace_id)
    assert a is not None and a.proposal_method is ProposalMethod.TRACE_RULES
    assert a.proposal_game is None
