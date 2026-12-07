"""A small planted-cause deployment shared by the attribution tests (built once)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from core.attribution import AttributionRegistry
from core.storage import Database
from demos import phase8_attribution as demo
from simulator.planted_loans import Plant, PlantedLoanWorld


@dataclass
class Small:
    world: demo.World
    sim: PlantedLoanWorld
    planted: dict[Plant, str]  # cause -> trace ID
    settings: AttributionRegistry


@pytest.fixture(scope="session")
def settings() -> AttributionRegistry:
    return AttributionRegistry.from_dir(demo.PLUGINS / "attribution")


@pytest.fixture(scope="session")
def small(settings) -> Iterator[Small]:
    """60 warm-up audits (the bureau feed goes stale at 30), then one probe per cause."""
    world = demo.make_world("standard", Database())
    sim = PlantedLoanWorld(cliff_z=3.0, degrade_at=30)
    for i in range(60):
        world.play(sim.warmup(i))
    probes = [sim.planted(p, 0) for p in demo.STANDARD_CAUSES]
    planted = {case.plant: world.audit(case) for case in probes}  # probes: audit all, then
    for case in probes:  # reveal (as the demo does)
        world.reveal(case)
    yield Small(world, sim, planted, settings)
    world.db.close()
