"""Planted causes are recovered over two simulated deployments (the pre-registered checks),
and the aggregate report ranks what to fix."""

from __future__ import annotations

from collections import Counter

import pytest

from core.contracts import ErrorCategory
from tests.kit.planted import Planted, PlantedRun, mismatches, run
from tests.kit.world import Plant


@pytest.fixture(scope="module")
def planted_run():
    r = run()
    yield r
    r.close()


def test_the_pre_registered_checks_hold(planted_run):
    assert mismatches(planted_run) == []
    assert {p.plant for p in planted_run.planted} == set(Plant) - {Plant.NONE}
    assert not any(planted_run.skipped.values())


def test_partial_production_loses_only_what_the_outcome_hides(planted_run):
    recall = planted_run.recall("production_partial")
    assert recall[Plant.MISSING_EVIDENCE] == 0.0
    assert all(v == 1.0 for k, v in recall.items() if k is not Plant.MISSING_EVIDENCE)


def test_the_aggregate_names_the_buggy_agent_and_recommends(planted_run):
    agg = planted_run.aggregate
    assert agg.attributions > 0
    assert "mock-selector@0.8.1-score-bug" in {a.agent for a in agg.agents}
    assert all(r.rank == i for i, r in enumerate(agg.recommendations, start=1))


def test_mismatches_reports_misses():
    r = PlantedRun(
        planted=[
            Planted("c1", "standard", Plant.POLICY_GAP, "trc_1", {"simulator_truth": None}),
            Planted(
                "c2",
                "standard",
                Plant.BAD_EVIDENCE,
                "trc_2",
                {"simulator_truth": ErrorCategory.BAD_EVIDENCE},
            ),
        ],
        standard=None,  # type: ignore[arg-type]
        hidden=None,  # type: ignore[arg-type]
        aggregate=None,  # type: ignore[arg-type]
        logs={},
        skipped={},
    )
    problems = mismatches(r)
    assert any("accuracy 0.500" in p for p in problems)
    assert any("recall of policy_gap 0.000" in p for p in problems)
    assert r.confusion("simulator_truth")[Plant.POLICY_GAP] == Counter({"none": 1})
