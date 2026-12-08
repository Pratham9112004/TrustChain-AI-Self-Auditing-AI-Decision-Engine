"""Source checks: revealed facts against the auditor's per-source observations."""

from __future__ import annotations

import pytest

from core.feedback import check_sources
from core.storage import Database
from tests.feedback.builders import WORLD, make_env, packs


@pytest.fixture(scope="module")
def trace():
    with Database() as db:
        yield make_env(db).audit(WORLD.case(0)).trace


def test_true_reports_are_all_confirmed(trace):
    case = WORLD.case(0)
    truth = {
        "project.monthly_budget": case.reports.requirements_budget,
        "service.monthly_cost": case.reports.registry_cost,
        "registry.trust_score": case.reports.registry_score,
    }
    checks = check_sources(trace, truth, packs().for_task("select_service"))
    by_type = {(c.source_type, c.field) for c in checks}
    assert ("doc.requirements", "project.monthly_budget") in by_type
    assert ("api.vendor_registry", "service.monthly_cost") in by_type
    assert ("api.vendor_registry", "registry.trust_score") in by_type
    registry_and_doc = [c for c in checks if c.source_type != "db.decision_register"]
    assert all(c.correct for c in registry_and_doc)
    assert checks == tuple(sorted(checks, key=lambda c: (c.source_type, c.source_id, c.field)))


def test_a_wrong_statement_is_refuted_within_the_pack_tolerance(trace):
    budget = WORLD.case(0).reports.requirements_budget
    pack = packs().for_task("select_service")
    near = check_sources(trace, {"project.monthly_budget": budget + 0.4}, pack)
    far = check_sources(trace, {"project.monthly_budget": budget + 100}, pack)
    assert [c.correct for c in near] == [True]  # tolerance abs 0.5
    assert [c.correct for c in far] == [False]
    assert far[0].stated == budget and far[0].actual == budget + 100


def test_derived_unknown_and_null_facts_are_not_checked(trace):
    assert check_sources(trace, {"service.cost_share": 0.1}) == ()  # derived observation
    assert check_sources(trace, {"project.status": "x"}) == ()  # never observed
    assert check_sources(trace, {"project.monthly_budget": None}) == ()


def test_free_text_cannot_be_judged_by_code(trace):
    # service.purpose is free text in the pack: code does not decide meaning, so no update.
    pack = packs().for_task("select_service")
    assert check_sources(trace, {"service.purpose": "Boat"}, pack) == ()


def test_without_a_pack_the_comparison_is_inferred_from_the_value(trace):
    score = WORLD.case(0).reports.registry_score
    checks = check_sources(trace, {"registry.trust_score": score})
    assert [c.correct for c in checks] == [True]
