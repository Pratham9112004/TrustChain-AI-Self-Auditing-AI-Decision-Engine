"""What the three Phase 9 domains share: evidence lookup for agents, the domain kit
interface, one simulated deployment per domain, and the simulator-truth reference.

Nothing here knows a domain. A **domain kit** (``refund.py``, ``code_review.py``,
``support_qa.py``) bundles what a domain brings: its simulated world, how the world's
raw records become a case file (through the plugin's evidence adapter), its agents
(one correct version, one buggy canary), and what the simulator knows about each case.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from core.contracts import (
    AuditTrace,
    Decision,
    DecisionProposal,
    Evidence,
    JsonPointerSpan,
    OutcomeReport,
    ReferenceMode,
    Source,
    Task,
)
from core.contracts.common import ScalarValue
from core.engine import AuditPipeline, InMemoryEvidenceStore
from core.evidence import Extraction
from core.evidence.reliability import SourceRegistry
from core.feedback import LearningLoop
from core.graph import GraphRepository
from core.storage import Database
from core.verification.pack import PackRegistry
from plugins.outcomes import default_outcome_adapters

ROOT = Path(__file__).resolve().parents[2]
PLUGINS = ROOT / "plugins"


# ---------------------------------------------------------------------- agents read evidence


class CaseFile:
    """An agent's view of its inputs: the sources and excerpts it was given.

    Agents take their inputs only from here, the way a real agent reads its tool
    outputs, so the attribution can re-run them on counterfactual evidence.
    """

    def __init__(self, sources: Sequence[Source], evidence: Sequence[Evidence]) -> None:
        self._type = {s.id: s.source_type for s in sources}
        self.evidence = tuple(evidence)

    def has(self, source_type: str) -> bool:
        return source_type in self._type.values()

    def at(self, source_type: str, pointer: str) -> Evidence | None:
        """The JSON leaf at ``pointer`` of the first source of this type."""
        for ev in self.evidence:
            span = ev.provenance.span
            if (
                self._type.get(ev.provenance.source_id) == source_type
                and isinstance(span, JsonPointerSpan)
                and span.pointer == pointer
            ):
                return ev
        return None

    def value(self, ev: Evidence | None) -> Any:
        return None if ev is None else json.loads(ev.content)

    def line(self, source_type: str, prefix: str) -> Evidence | None:
        """The first excerpt of a source of this type that starts with ``prefix``."""
        for ev in self.evidence:
            if self._type.get(ev.provenance.source_id) == source_type and ev.content.startswith(
                prefix
            ):
                return ev
        return None

    def containing(self, source_type: str, text: str) -> Evidence | None:
        for ev in self.evidence:
            if self._type.get(ev.provenance.source_id) == source_type and text in ev.content:
                return ev
        return None


class Agent(Protocol):
    agent_id: str
    version: str

    def propose(
        self,
        task: Task,
        sources: Sequence[Source],
        evidence: Sequence[Evidence],
        submitted_at: datetime,
        proposal_id: str | None = None,
    ) -> DecisionProposal: ...


class Agents:
    """The agent replay hook (``AgentReplayer``) and the reference agent of one domain."""

    def __init__(self, versions: Sequence[Agent], reference: Agent) -> None:
        self.versions = {a.version: a for a in versions}
        self.reference = reference

    def _run(self, agent: Agent, trace: AuditTrace, evidence: Sequence[Evidence]):  # type: ignore[no-untyped-def]
        p = trace.proposal
        return agent.propose(p.task, trace.sources, evidence, p.submitted_at, proposal_id=p.id)

    def rerun(self, trace: AuditTrace, evidence: tuple[Evidence, ...]) -> DecisionProposal:
        return self._run(self.versions[trace.proposal.agent_version], trace, evidence)

    def reference_proposal(
        self, trace: AuditTrace, evidence: tuple[Evidence, ...]
    ) -> DecisionProposal:
        return self._run(self.reference, trace, evidence)


# ---------------------------------------------------------------------- the domain kit


class SimCase(Protocol):
    """What every simulated case offers (the worlds in ``simulator/``)."""

    index: int
    case_id: str

    @property
    def reveal_after(self) -> Any: ...  # timedelta | None: None = never revealed

    def revealed_facts(self) -> dict[str, ScalarValue]: ...

    def outcome_payload(self) -> dict[str, object]: ...


class DomainKit(Protocol):
    name: str
    task_kind: str
    outcome_adapter: str
    priors_file: str
    #: The source type whose reports the world degrades at ``degrade_at``.
    degrading: str
    degrade_at: int
    agents: Agents
    #: One-line descriptions for the plugin table (the simulator's design, not code).
    world_text: str
    outcome_text: str
    agents_text: str

    def case(self, index: int) -> SimCase: ...

    def ingest(self, case: Any, when: datetime) -> tuple[Extraction, ...]: ...

    def agent_for(self, case: Any) -> Agent: ...

    def p_correct(self, case: Any, trace: AuditTrace, decision: Decision) -> float | None:
        """P(``decision``, as proposed in ``trace``, is right | every true fact)."""
        ...


# ---------------------------------------------------------------------- one deployment


@dataclass
class Deployment:
    """One domain's deployment of the shared auditor: its own audit database, log and
    learning loop (reliability and calibration are learned per deployment)."""

    kit: DomainKit
    db: Database
    repo: GraphRepository
    loop: LearningLoop
    base: AuditPipeline
    store: InMemoryEvidenceStore
    pipeline: AuditPipeline
    pipelines: dict[str, AuditPipeline] = field(default_factory=dict)
    cases: dict[str, Any] = field(default_factory=dict)
    traces: dict[str, str] = field(default_factory=dict)  # case ID -> trace ID
    audited_at: dict[str, datetime] = field(default_factory=dict)

    @classmethod
    def open(
        cls,
        kit: DomainKit,
        base: AuditPipeline,
        store: InMemoryEvidenceStore,
        clock: Callable[[], datetime],
        db: Database | None = None,
    ) -> Deployment:
        db = db or Database()
        repo = GraphRepository(db, clock=clock)
        priors = SourceRegistry.from_yaml(PLUGINS / "source_priors" / kit.priors_file)
        packs = PackRegistry.from_dir(PLUGINS / "verification_packs")
        loop = LearningLoop(repo, priors, default_outcome_adapters(), packs=packs, clock=clock)
        pipeline = base.with_reliability(priors)
        return cls(kit, db, repo, loop, base, store, pipeline)

    def audit(self, case: Any, when: datetime) -> AuditTrace:
        """Audit a case with the reliability learned so far; store and log it."""
        registry = self.loop.registry()
        if self.pipeline.component_versions.source_priors != registry.version:
            self.pipeline = self.base.with_reliability(registry)
        self.pipelines.setdefault(registry.version, self.pipeline)
        extractions = self.kit.ingest(case, when)
        for x in extractions:
            self.store.ingest(x)
        sources = [x.source for x in extractions]
        evidence = [e for x in extractions for e in x.evidence]
        task = Task(kind=self.kit.task_kind, case_id=case.case_id)
        proposal = self.kit.agent_for(case).propose(task, sources, evidence, when)
        result = self.pipeline.audit(proposal)
        self.repo.save(result.trace)
        self.cases[case.case_id] = case
        self.traces[case.case_id] = result.trace_id
        self.audited_at[case.case_id] = when
        return result.trace

    def reveal(self, case_id: str, when: datetime):  # type: ignore[no-untyped-def]
        """The world reports the case's outcome; the learning loop learns from it."""
        case = self.cases[case_id]
        return self.loop.record(
            OutcomeReport(
                trace_id=self.traces[case_id],
                adapter=self.kit.outcome_adapter,
                payload=case.outcome_payload(),
                observed_at=when,
                reported_by="simulator",
            )
        )

    def pipeline_for(self, trace: AuditTrace) -> AuditPipeline:
        return self.pipelines[trace.component_versions.source_priors or ""]


# ---------------------------------------------------------------------- simulator truth


@dataclass(frozen=True)
class SimReference:
    """Simulator truth for one domain: every true fact, the true probability that a
    decision is right, the agent replay hook and the reference agent."""

    deployment: Deployment
    mode: ReferenceMode = ReferenceMode.SIMULATOR_TRUTH

    @property
    def replayer(self) -> Agents:
        return self.deployment.kit.agents

    def facts(self, trace: AuditTrace, outcome: object) -> Mapping[str, ScalarValue]:
        return self.deployment.cases[trace.case_id].revealed_facts()

    def p_correct(self, trace: AuditTrace, decision: Decision) -> float | None:
        case = self.deployment.cases[trace.case_id]
        return self.deployment.kit.p_correct(case, trace, decision)

    def reference_proposal(
        self, trace: AuditTrace, evidence: tuple[Evidence, ...]
    ) -> DecisionProposal | None:
        return self.deployment.kit.agents.reference_proposal(trace, evidence)
