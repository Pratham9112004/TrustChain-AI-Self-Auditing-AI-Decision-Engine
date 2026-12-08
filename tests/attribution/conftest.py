"""A small planted-cause deployment shared by the attribution tests (built once)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from core.attribution import AttributionRegistry
from core.storage import Database
from tests.kit import attribution_settings
from tests.kit.planted import STANDARD_CAUSES, World, make_world
from tests.kit.world import Plant, PlantedServiceWorld


@dataclass
class Small:
    world: World
    sim: PlantedServiceWorld
    planted: dict[Plant, str]  # cause -> trace ID
    settings: AttributionRegistry


@pytest.fixture(scope="session")
def settings() -> AttributionRegistry:
    return attribution_settings()


@pytest.fixture(scope="session")
def small(settings) -> Iterator[Small]:
    """60 warm-up audits (the registry feed goes stale at 30), then one probe per cause."""
    world = make_world("standard", Database())
    sim = PlantedServiceWorld(cliff_z=3.0, degrade_at=30)
    for i in range(60):
        world.play(sim.warmup(i))
    probes = [sim.planted(p, 0) for p in STANDARD_CAUSES]
    planted = {case.plant: world.audit(case) for case in probes}  # probes: audit all, then
    for case in probes:  # reveal
        world.reveal(case)
    yield Small(world, sim, planted, settings)
    world.db.close()
