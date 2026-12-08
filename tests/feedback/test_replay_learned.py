"""Audits made under learned reliability: the pipeline swap and their replay."""

from __future__ import annotations

from cli.catalog import pipeline_for, priors_for
from core.evidence.reliability import SourceRegistry
from core.replay import replay
from core.storage import Database
from tests.feedback.builders import WORLD, base_registry, make_env, report
from tests.kit import PLUGINS


def test_with_reliability_swaps_only_the_registry():
    with Database() as db:
        env = make_env(db)
        learned = SourceRegistry(default=base_registry().default)
        swapped = env.pipeline.with_reliability(learned)
        assert swapped.reliability is learned and env.pipeline.reliability == base_registry()
        assert swapped.component_versions.source_priors == learned.version
        assert env.pipeline.component_versions.source_priors == base_registry().version
        assert swapped.stages == env.pipeline.stages


def test_an_audit_under_learned_reliability_replays_from_the_stored_snapshot():
    with Database() as db:
        env = make_env(db)
        for i in range(3):
            case = WORLD.case(i)
            res = env.audit(case)
            env.loop.record(report(res.trace_id, case))
        result = env.audit(WORLD.case(3))
        version = result.trace.component_versions.source_priors
        assert version != base_registry().version
        assert priors_for(version, db, PLUGINS) == env.loop.registry()
        replayed = replay(
            result.trace, lambda s: pipeline_for(result.trace, s, db, plugins=PLUGINS)
        )
        assert replayed.identical, replayed.render()


def test_unknown_priors_fall_back_to_the_empty_registry():
    with Database() as db:
        assert priors_for("priors@000000000000", db, PLUGINS) == SourceRegistry()
        assert priors_for(None, db, PLUGINS) == SourceRegistry()
        assert priors_for(base_registry().version, db, PLUGINS) == base_registry()
        # the shipped plugin directory holds no priors: the kit's version is unknown there
        assert priors_for(base_registry().version, db) == SourceRegistry()
