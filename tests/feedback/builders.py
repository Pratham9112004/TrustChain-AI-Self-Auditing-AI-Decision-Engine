"""A small learning environment: the kit's service world, mock selector and auditor, in memory."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from core.contracts import AuditedDecision, OutcomeReport
from core.contracts.calibration import CalibrationSettings
from core.engine import AuditPipeline, InMemoryEvidenceStore, default_pipeline
from core.evidence.reliability import SourceRegistry
from core.feedback import LearningLoop, LearningSettings
from core.graph import GraphRepository
from core.storage import Database
from core.verification.pack import PackRegistry
from plugins.outcomes import default_outcome_adapters
from tests.kit import packs as kit_packs
from tests.kit import policies, priors
from tests.kit.learning import case_file, outcome_report
from tests.kit.world import ServiceWorld, SimCase

T = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
WORLD = ServiceWorld()

#: Tiny guards so a dozen outcomes go none -> Platt -> isotonic.
SETTINGS = LearningSettings(
    discount=0.9,
    refit_every=3,
    calibration=CalibrationSettings(window=12, min_samples=4, min_per_class=1, isotonic_min=9),
)


def base_registry() -> SourceRegistry:
    return priors("service")


def packs() -> PackRegistry:
    return kit_packs()


@dataclass
class Env:
    db: Database
    repo: GraphRepository
    loop: LearningLoop
    store: InMemoryEvidenceStore
    pipeline: AuditPipeline

    def audit(self, case: SimCase) -> AuditedDecision:
        registry = self.loop.registry()
        if self.pipeline.component_versions.source_priors != registry.version:
            self.pipeline = self.pipeline.with_reliability(registry)
        result = self.pipeline.audit(case_file(case, self.store))
        self.repo.save(result.trace)
        return result


def make_env(db: Database, settings: LearningSettings | None = None) -> Env:
    repo = GraphRepository(db, clock=lambda: T)
    loop = LearningLoop(
        repo, base_registry(), default_outcome_adapters(), packs=packs(), settings=settings,
        clock=lambda: T,
    )  # fmt: skip
    store = InMemoryEvidenceStore()
    pipeline = default_pipeline(
        store,
        policies=policies(),
        packs=packs(),
        reliability=base_registry(),
        clock=lambda: T,
    )
    return Env(db, repo, loop, store, pipeline)


def report(trace_id: str, case: SimCase, **payload: object) -> OutcomeReport:
    """The case's outcome (``payload`` overrides fields, e.g. to send a bad one)."""
    return outcome_report(trace_id, case.regressed, case.revealed_facts(), T, **payload)
