"""Learning is measurable over a seeded stream: calibration error falls, the calibrator
goes none -> Platt -> isotonic, and a source that degrades loses reliability (and only it).
"""

from __future__ import annotations

import pytest

from core.storage import Database
from tests.kit.learning import DEGRADING, mismatches, run
from tests.kit.world import ServiceWorld


@pytest.fixture(scope="module")
def short_run():
    """300 decisions; the registry's billing feed goes stale at 150."""
    with Database() as db:
        return run(db, n=300, world=ServiceWorld(degrade_at=150))


def test_the_pre_registered_checks_hold(short_run):
    assert mismatches(short_run) == []


def test_calibrated_values_are_prequential_and_appear_only_with_a_model(short_run):
    for row in short_run.rows:
        assert (row.calibrated is not None) == (row.method in ("platt", "isotonic"))
    assert short_run.rows[0].calibrated is None and short_run.rows[0].method == "none"


def test_the_degrading_source_falls_only_after_it_degrades(short_run):
    d = short_run.world.degrade_at
    registry = [r.reliability[DEGRADING] for r in short_run.rows]
    assert min(registry[:d]) > 0.9
    assert registry[-1] < registry[d - 1] - 0.2


def test_every_check_reports_its_own_failure():
    with Database() as db:
        tiny = run(db, n=40, world=ServiceWorld(degrade_at=400))
    problems = mismatches(tiny, block=20)
    assert any("calibration methods" in p for p in problems)
    assert any("before the registry degrades" in p for p in problems)
