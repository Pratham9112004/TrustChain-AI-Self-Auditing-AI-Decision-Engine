"""Error attribution on planted causes: simulated deployments of the full auditor.

Two deployments run the real auditor and the real learning loop over a
``PlantedServiceWorld`` (``tests/kit/world.py``):

- the **standard world**: warm-up cases (ordinary source errors; a stale registry feed
  from the middle of the warm-up; a cost cliff just under the 43% limit), then planted
  cases of six causes;
- the **hidden-risk world**: adoptions go wrong far more often than any evidence shows;
  after a warm-up the calibrator knows it, then MISCALIBRATION cases are planted.

Every planted case goes wrong for one known reason. The attribution engine never sees
the label. Planted cases are **probes**: all are audited with what the warm-up taught,
and only then are their outcomes revealed. (Played one by one, a run of cases that are
*all* errors by construction would teach the loop that errors are the norm.)

Each planted audit is attributed in three modes, from the same stored audits:

- ``simulator_truth``: all true facts, expected-regret backtests, the agent replay hook
  and a reference agent (``SimReference``);
- ``production``: the facts the outcome revealed, realized-regret backtests, no agent hook;
- ``production_partial``: as production, but the outcome reveals only the budget, cost
  and trust score (not the incident flag).

Acceptance (``mismatches``, fixed before the first run): in ``simulator_truth`` mode the
top cause matches the planted one for at least 90% of planted audits, and for at least
80% of each cause's audits.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from core.attribution import (
    AttributionEngine,
    AttributionRegistry,
    AttributionStore,
    ProductionReference,
    build_report,
)
from core.attribution.report import AttributionReport
from core.contracts import (
    AuditTrace,
    Decision,
    DecisionProposal,
    ErrorAttribution,
    ErrorCategory,
    Evidence,
    Outcome,
    ReferenceMode,
    Task,
)
from core.contracts.common import ScalarValue
from core.engine import AuditPipeline, InMemoryEvidenceStore, default_pipeline
from core.evidence import Extraction
from core.feedback import LearningLoop
from core.graph import GraphRepository
from core.ledger import LogReport, verify_log
from core.storage import Database
from plugins.outcomes import default_outcome_adapters
from tests.kit import attribution_settings, packs, policies, priors
from tests.kit.agents import BUGGY, CORRECT, Selector, SelectorAgents
from tests.kit.learning import outcome_report
from tests.kit.service import TASK_KIND, register, registry, requirements
from tests.kit.world import Plant, PlantedCase, PlantedServiceWorld

START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
STANDARD_CAUSES = (
    Plant.BAD_EVIDENCE,
    Plant.MISSING_EVIDENCE,
    Plant.UNRESOLVED_CONFLICT,
    Plant.POLICY_GAP,
    Plant.AGENT_REASONING_ERROR,
    Plant.IRREDUCIBLE_NOISE,
)
MODES = ("simulator_truth", "production", "production_partial")
#: What a team typically learns after the fact (no registry flags).
PARTIAL_FACTS = (
    "project.monthly_budget",
    "project.annual_budget",
    "service.monthly_cost",
    "registry.trust_score",
)
ACCURACY_BAR = 0.9
RECALL_BAR = 0.8
#: Log-odds added to the true risk for cost shares in the cliff band (standard world).
CLIFF_Z = 3.0
#: Log-odds of risk no source reports (hidden-risk world). At 3.5, adoptions were still
#: right ~60% of the time: the calibrated probability stayed above the 0.5 gate and the
#: errors were, correctly, noise. 5.0 puts it below the gate.
HIDDEN_RISK_Z = 5.0


# ---------------------------------------------------------------------- the world -> audits


def case_file(case: PlantedCase, store: InMemoryEvidenceStore, when: datetime) -> list[Extraction]:
    """Ingest what the sources report."""
    r, name, cid = case.reports, f"Team {case.case_id}", case.case_id
    req = requirements(cid, r.requirements_budget, owner=name, when=when, extracted=when)
    reg = register(
        cid,
        when=when,
        extracted=when,
        owner=name,
        vendor="Northwind Cloud",
        annual_budget=round(r.register_annual_budget, 2),
        contract_value=case.truth.contract_value,
        monthly_cost=r.register_monthly_cost,
        purpose="Event streaming",
    )
    api = registry(
        cid,
        score=r.registry_score,
        monthly_cost=r.registry_cost,
        has_incident=r.registry_has_incident,
        incident_last=True,
        when=when,
        extracted=when,
    )
    for x in (req, reg, api):
        store.ingest(x)
    return [req, reg, api]


def propose(
    case: PlantedCase, extractions: Sequence[Extraction], when: datetime
) -> DecisionProposal:
    agent: Selector = BUGGY if case.buggy_agent else CORRECT
    sources = [x.source for x in extractions]
    evidence = [e for x in extractions for e in x.evidence]
    return agent.propose(Task(kind=TASK_KIND, case_id=case.case_id), sources, evidence, when)


@dataclass
class World:
    """One simulated deployment: its audit database, learning loop and pipelines."""

    name: str
    db: Database
    repo: GraphRepository
    loop: LearningLoop
    store: InMemoryEvidenceStore
    pipeline: AuditPipeline
    clock: dict[str, datetime]
    pipelines: dict[str, AuditPipeline] = field(default_factory=dict)
    cases: dict[str, PlantedCase] = field(default_factory=dict)  # by case ID
    traces: dict[str, str] = field(default_factory=dict)  # case ID -> trace ID
    audited_at: dict[str, datetime] = field(default_factory=dict)  # case ID -> audit time
    step: int = 0

    def play(self, case: PlantedCase) -> str:
        """Audit a case with what has been learned so far, then reveal its outcome."""
        trace_id = self.audit(case)
        self.reveal(case)
        return trace_id

    def audit(self, case: PlantedCase) -> str:
        """Audit a case with what has been learned so far (its outcome comes later)."""
        when = START + timedelta(hours=self.step)
        self.clock["t"] = when
        self.step += 1
        learned = self.loop.registry()
        if self.pipeline.component_versions.source_priors != learned.version:
            self.pipeline = self.pipeline.with_reliability(learned)
        self.pipelines.setdefault(learned.version, self.pipeline)
        extractions = case_file(case, self.store, when)
        result = self.pipeline.audit(propose(case, extractions, when))
        self.repo.save(result.trace)
        self.cases[case.case_id] = case
        self.traces[case.case_id] = result.trace_id
        self.audited_at[case.case_id] = when
        return result.trace_id

    def reveal(self, case: PlantedCase) -> None:
        """Record the case's outcome 90 days after its audit (the loop learns from it)."""
        self.clock["t"] = self.audited_at[case.case_id] + timedelta(days=90)
        self.loop.record(
            outcome_report(
                self.traces[case.case_id], case.regressed, case.revealed_facts(), self.clock["t"]
            )
        )

    def pipeline_for(self, trace: AuditTrace) -> AuditPipeline:
        return self.pipelines[trace.component_versions.source_priors or ""]


def make_world(name: str, db: Database) -> World:
    clock = {"t": START}
    repo = GraphRepository(db, clock=lambda: clock["t"])
    base = priors("service")
    loop = LearningLoop(
        repo, base, default_outcome_adapters(), packs=packs(), clock=lambda: clock["t"]
    )
    store = InMemoryEvidenceStore()
    pipeline = default_pipeline(
        store, policies=policies(), packs=packs(), reliability=base, clock=lambda: clock["t"]
    )
    return World(name, db, repo, loop, store, pipeline, clock)


# ---------------------------------------------------------------------- references


@dataclass(frozen=True)
class SimReference:
    """World truth: every true fact, the true risk, the agent hook and a reference agent."""

    cases: Mapping[str, PlantedCase]
    agents: SelectorAgents
    mode: ReferenceMode = ReferenceMode.SIMULATOR_TRUTH

    @property
    def replayer(self) -> SelectorAgents:
        return self.agents

    def facts(self, trace: AuditTrace, outcome: Outcome) -> Mapping[str, ScalarValue]:
        return self.cases[trace.case_id].revealed_facts()

    def p_correct(self, trace: AuditTrace, decision: Decision) -> float | None:
        p = self.cases[trace.case_id].p_regress
        if decision is Decision.APPROVE:
            return 1.0 - p
        if decision is Decision.DENY:
            return p
        return None

    def reference_proposal(
        self, trace: AuditTrace, evidence: tuple[Evidence, ...]
    ) -> DecisionProposal | None:
        return self.agents.reference_proposal(trace, evidence)


@dataclass(frozen=True)
class PartialReference(ProductionReference):
    """Production, where the outcome reveals only some fields."""

    keep: tuple[str, ...] = PARTIAL_FACTS

    def facts(self, trace: AuditTrace, outcome: Outcome) -> Mapping[str, ScalarValue]:
        return {k: v for k, v in outcome.revealed_facts.items() if k in self.keep}


def engine_for(world: World, mode: str, settings: AttributionRegistry) -> AttributionEngine:
    reference = {
        "simulator_truth": lambda: SimReference(world.cases, SelectorAgents()),
        "production": ProductionReference,
        "production_partial": PartialReference,
    }[mode]()
    store = AttributionStore(world.repo) if mode != "production_partial" else None
    return AttributionEngine(
        world.loop,
        world.pipeline_for,
        settings=settings,
        reference=reference,
        store=store,
        clock=lambda: world.clock["t"],
    )


# ---------------------------------------------------------------------- the run


@dataclass
class Planted:
    case_id: str
    world: str
    plant: Plant
    trace_id: str
    found: dict[str, ErrorCategory | None] = field(default_factory=dict)  # mode -> primary


@dataclass
class PlantedRun:
    planted: list[Planted]
    standard: World
    hidden: World
    aggregate: AttributionReport
    logs: dict[str, LogReport]
    skipped: dict[str, list[str]]

    def close(self) -> None:
        """Close both worlds' databases (the run's results stay readable)."""
        for w in (self.standard, self.hidden):
            w.db.close()

    def confusion(self, mode: str) -> dict[Plant, Counter[str]]:
        out: dict[Plant, Counter[str]] = defaultdict(Counter)
        for p in self.planted:
            got = p.found.get(mode)
            out[p.plant][got.value if got is not None else "none"] += 1
        return out

    def accuracy(self, mode: str) -> float:
        hits = sum(
            p.found.get(mode) is not None and p.found[mode].value == p.plant.value  # type: ignore[union-attr]
            for p in self.planted
        )
        return hits / len(self.planted)

    def recall(self, mode: str) -> dict[Plant, float]:
        out: dict[Plant, float] = {}
        for plant, row in sorted(self.confusion(mode).items()):
            out[plant] = row[plant.value] / sum(row.values())
        return out


def run(
    *,
    warmup: int = 80,
    per_cause: int = 2,
    hidden_warmup: int = 100,
    degrade_at: int | None = 40,
    settings: AttributionRegistry | None = None,
) -> PlantedRun:
    """The planted-cause run over both worlds; the aggregate covers the planted audits."""
    settings = settings or attribution_settings()
    standard = make_world("standard", Database())
    world = PlantedServiceWorld(cliff_z=CLIFF_Z, degrade_at=degrade_at)
    for i in range(warmup):
        standard.play(world.warmup(i))
    planted: list[Planted] = []
    probes = [world.planted(plant, k) for k in range(per_cause) for plant in STANDARD_CAUSES]
    for case in probes:
        planted.append(Planted(case.case_id, "standard", case.plant, standard.audit(case)))
    for case in probes:
        standard.reveal(case)

    hidden = make_world("hidden_risk", Database())
    hidden_world = PlantedServiceWorld(
        seed=9,
        hidden_risk_z=HIDDEN_RISK_Z,
        share_range=(0.10, 0.36),
        score_mean=730.0,
        band_share=0.0,
    )
    for i in range(hidden_warmup):
        hidden.play(hidden_world.warmup(i))
    probes = [hidden_world.planted(Plant.MISCALIBRATION, k) for k in range(per_cause)]
    for case in probes:
        planted.append(Planted(case.case_id, "hidden_risk", case.plant, hidden.audit(case)))
    for case in probes:
        hidden.reveal(case)

    skipped: dict[str, list[str]] = defaultdict(list)
    batch = None
    for w in (standard, hidden):
        ids = [p.trace_id for p in planted if p.world == w.name]
        for mode in MODES:
            out = engine_for(w, mode, settings).run(ids)
            primary = {a.trace_id: a.primary for a in out.attributions}
            skipped[mode] += [f"{s.trace_id}: {s.reason}" for s in out.skipped]
            for p in planted:
                if p.world == w.name:
                    p.found[mode] = primary.get(p.trace_id)
            if w is standard and mode == "production":
                batch = out
    assert batch is not None
    attributions: list[ErrorAttribution] = batch.attributions
    agents = {
        a.trace_id: "{0.agent_id}@{0.agent_version}".format(
            standard.repo.load_trace(a.trace_id).proposal
        )
        for a in attributions
    }
    aggregate = build_report(
        attributions,
        agents=agents,
        reliability={t: s.mean for t, s in standard.loop.states().items()},
        settings=settings.for_task(TASK_KIND).recommendations,
    )
    return PlantedRun(
        planted=planted,
        standard=standard,
        hidden=hidden,
        aggregate=aggregate,
        logs={w.name: verify_log(w.db) for w in (standard, hidden)},
        skipped=dict(skipped),
    )


def mismatches(r: PlantedRun) -> list[str]:
    """The pre-registered acceptance checks that fail (empty: all pass)."""
    out: list[str] = []
    acc = r.accuracy("simulator_truth")
    if acc < ACCURACY_BAR:
        out.append(f"simulator_truth accuracy {acc:.3f} < {ACCURACY_BAR}")
    for plant, rec in r.recall("simulator_truth").items():
        if rec < RECALL_BAR:
            out.append(f"simulator_truth recall of {plant.value} {rec:.3f} < {RECALL_BAR}")
    out += [f"audit log of {name}: {log.render()}" for name, log in r.logs.items() if not log.ok]
    return out
