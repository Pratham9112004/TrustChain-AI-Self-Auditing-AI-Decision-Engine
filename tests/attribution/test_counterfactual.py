"""Counterfactual replays of stored audits: partial re-runs and evidence edits."""

from __future__ import annotations

import json

import pytest

from core.attribution import Change, CounterfactualRunner, ReplayError
from core.attribution.counterfactual import EvidenceEdit, apply_edits, rewrite, supply
from core.contracts import JsonPointerSpan, StepKind, VerdictCode
from core.engine import InMemoryEvidenceStore, default_pipeline
from core.verification.pack import PackRegistry
from tests.kit import PLUGINS
from tests.kit.world import Plant


@pytest.fixture(scope="module")
def pack():
    return PackRegistry.from_dir(PLUGINS / "verification_packs").for_task("select_service")


def _trace(small, plant: Plant):
    return small.world.repo.load_trace(small.planted[plant])


def _runner(small, plant: Plant) -> CounterfactualRunner:
    t = _trace(small, plant)
    return CounterfactualRunner(t, small.world.pipeline_for(t))


def test_change_starts_at_the_earliest_stage_it_affects():
    assert Change().start() is StepKind.DECIDE
    assert Change(threshold=0.4).start() is StepKind.ASSESS_CONFIDENCE
    assert Change(rules=()).start() is StepKind.DETECT_CONFLICTS
    assert Change(rules=(), same_reads=True).start() is StepKind.EVALUATE_POLICY
    assert Change(rules=(), evidence=()).start() is StepKind.OBSERVE


@pytest.mark.parametrize("plant", [Plant.BAD_EVIDENCE, Plant.UNRESOLVED_CONFLICT, Plant.POLICY_GAP])
def test_an_unchanged_replay_reproduces_the_stored_verdict_from_every_stage(small, plant):
    t = _trace(small, plant)
    runner = _runner(small, plant)
    changes = [
        Change(),
        Change(threshold=runner.threshold),
        Change(rules=t.policy_rules, same_reads=True),
        Change(rules=t.policy_rules),
        Change(evidence=t.evidence),
        Change(proposal=t.proposal),
    ]
    for change in changes:
        ctx = runner.run(change)
        assert ctx.verdict is not None
        assert ctx.verdict.code is t.verdict.code, change.start()
        assert ctx.verdict.blockers == t.verdict.blockers
        assert ctx.verdict.confidence.overall == t.verdict.confidence.overall


def test_a_corrected_budget_blocks_the_bad_evidence_approval(small, pack):
    t = _trace(small, Plant.BAD_EVIDENCE)
    case = small.world.cases[t.case_id]
    runner = _runner(small, Plant.BAD_EVIDENCE)
    doc = next(s for s in t.sources if s.source_type == "doc.requirements")
    ev = next(
        e for e in t.evidence
        if e.provenance.source_id == doc.id and "Monthly budget" in e.content
    )  # fmt: skip
    fixed = rewrite(
        ev, "project.monthly_budget", case.truth.monthly_budget, pack, "doc.requirements"
    )
    assert fixed is not None and fixed.id == ev.id and fixed.content_hash != ev.content_hash
    assert f"{case.truth.monthly_budget:,.2f}" in fixed.content
    assert t.verdict.code in (VerdictCode.ALLOW, VerdictCode.ALLOW_WITH_WARNINGS)
    ctx = runner.run(Change(evidence=apply_edits(t.evidence, [EvidenceEdit({ev.id: fixed})])))
    assert ctx.verdict is not None and ctx.verdict.code is VerdictCode.BLOCK


def test_rewrite_json_keeps_the_type_and_refuses_what_the_map_cannot_state(small, pack):
    t = _trace(small, Plant.BAD_EVIDENCE)
    registry = next(s for s in t.sources if s.source_type == "api.vendor_registry")
    score = next(
        e for e in t.evidence
        if e.provenance.source_id == registry.id
        and isinstance(e.provenance.span, JsonPointerSpan)
        and e.provenance.span.pointer == "/body/score"
    )  # fmt: skip
    new = rewrite(score, "registry.trust_score", 655.0, pack, "api.vendor_registry")
    assert (
        new is not None
        and json.loads(new.content) == 655
        and isinstance(json.loads(new.content), int)
    )
    assert rewrite(score, "service.monthly_cost", 1.0, pack, "api.vendor_registry") is None
    assert rewrite(score, "registry.trust_score", 655, pack, "no.such.source") is None
    budget = next(e for e in t.evidence if "Monthly budget" in e.content)
    assert rewrite(budget, "service.vendor", "X", pack, "doc.requirements") is None  # not this line


def test_supply_adds_an_excerpt_only_where_the_field_map_reads_json(small, pack):
    t = _trace(small, Plant.MISSING_EVIDENCE)
    registry = next(s for s in t.sources if s.source_type == "api.vendor_registry")
    added = supply(registry, "registry.has_incident", True, pack)
    assert added is not None and added.content == "true"
    assert added.provenance.source_id == registry.id
    assert added.provenance.extracted_at == registry.received_at
    doc = next(s for s in t.sources if s.source_type == "doc.requirements")
    assert supply(doc, "project.monthly_budget", 4000.0, pack) is None  # text only
    assert supply(registry, "service.vendor", "X", pack) is None  # not read from the registry
    out = apply_edits(t.evidence, [EvidenceEdit({}, (added,)), EvidenceEdit({}, (added,))])
    assert len(out) == len(t.evidence) + 1


def test_supplying_the_omitted_incident_blocks_the_approval(small, pack):
    t = _trace(small, Plant.MISSING_EVIDENCE)
    registry = next(s for s in t.sources if s.source_type == "api.vendor_registry")
    added = supply(registry, "registry.has_incident", True, pack)
    assert added is not None
    ctx = _runner(small, Plant.MISSING_EVIDENCE).run(
        Change(evidence=apply_edits(t.evidence, [EvidenceEdit({}, (added,))]))
    )
    assert ctx.verdict is not None
    assert ctx.verdict.code is not t.verdict.code


def test_a_threshold_cannot_change_without_a_policy_pack(small):
    t = _trace(small, Plant.POLICY_GAP)
    bare = default_pipeline(InMemoryEvidenceStore())
    with pytest.raises(ReplayError, match="no policy pack"):
        CounterfactualRunner(t, bare).run(Change(threshold=0.9))


@pytest.mark.parametrize(
    ("value", "raw", "want"),
    [
        (4000.0, "5,000.00", "4,000.00"),
        (4000.5, "5000.0", "4000.5"),
        (4000.25, "5000", "4000.25"),  # no decimals in the original, but the value has some
        (4000, "5000", "4000"),
        (True, "no", "yes"),
        (False, "true", "false"),
        ("Acme", "Initech", "Acme"),
    ],
)
def test_format_writes_a_value_the_way_the_original_was_written(value, raw, want):
    from core.attribution.counterfactual import _format

    assert _format(value, raw) == want
