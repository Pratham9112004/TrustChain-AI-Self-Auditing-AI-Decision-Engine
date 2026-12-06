"""A small learning environment: the Phase 7 demo's world, agent and pipeline, in memory."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from core.contracts import AuditedDecision, OutcomeReport
from core.engine import AuditPipeline, InMemoryEvidenceStore, default_pipeline
from core.evidence.reliability import SourceRegistry
from core.feedback import LearningLoop, LearningSettings
from core.graph import GraphRepository
from core.policy.pack import PolicyRegistry
from core.storage import Database
from core.verification.pack import PackRegistry
from demos.phase7_learning import PLUGINS, case_file
from plugins.outcomes import default_outcome_adapters
from simulator.loan_world import LoanWorld, SimCase

T = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
WORLD = LoanWorld()


def base_registry() -> SourceRegistry:
    return SourceRegistry.from_yaml(PLUGINS / "source_priors" / "loan.yaml")


def packs() -> PackRegistry:
    return PackRegistry.from_dir(PLUGINS / "verification_packs")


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
        policies=PolicyRegistry.from_dir(PLUGINS / "policy_packs"),
        packs=packs(),
        reliability=base_registry(),
        clock=lambda: T,
    )
    return Env(db, repo, loop, store, pipeline)


def loan_report(trace_id: str, case: SimCase, **payload: object) -> OutcomeReport:
    body = {"defaulted": case.defaulted, "revealed_facts": case.revealed_facts(), **payload}
    return OutcomeReport(
        trace_id=trace_id,
        adapter="loan_repayment",
        payload=body,
        observed_at=T,
        reported_by="simulator",
    )
