"""The TrustChain service for one project: submit, answer, share, report (ADR-058/059).

Every integration (the MCP server, the CLI) goes through this class, so each path
writes the same database, events and records:

- ``submit`` collects the evidence, audits the decision with the project's effective
  packs, stores the trace (logged), records its visibility (logged), supersedes the
  audit it revises (logged), computes corrections, and writes the readable record;
- ``decide`` records a person's approval or rejection of a pending audit;
- ``share`` / ``make_private`` move a record between ``shared/`` and ``private/``;
- ``report_outcome`` records what later happened to a decision.

The service never commits anything to git.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from core.contracts import (
    ApprovalChannel,
    AuditTrace,
    Correction,
    HumanChoice,
    HumanDecision,
    OutcomeNote,
    OutcomeReporter,
    OutcomeStatus,
    Superseded,
    VerdictCode,
    Visibility,
    VisibilityActor,
    VisibilityChange,
)
from core.corrections import compute_corrections, reword_corrections
from core.engine import default_pipeline
from core.engine.artifacts import SqlArtifactStore
from core.evidence import SqlEvidenceStore
from core.graph import GraphRepository
from core.ledger import EventStore, verify_log
from core.review import LLMReviewer
from core.storage import Database
from core.verification.llm import CachedLLM, LLMEntailmentVerifier, LLMProvider, SqlLLMCache
from trustchain.collect import Collector
from trustchain.confidential import classify, secret_patterns
from trustchain.config import LLMProviderName, LLMSettings, Packs, ProjectPaths, load_policy
from trustchain.records import AuditState, Status, fold, render_index, write_records
from trustchain.submission import Submission


class TrustChainError(ValueError):
    """A request the service refuses (unknown audit, wrong state...)."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class SubmitResult:
    state: AuditState
    corrections: tuple[Correction, ...]
    record: str
    """Path of the readable record, relative to the project root."""
    notes: tuple[str, ...]


def provider_from_policy(llm: LLMSettings) -> tuple[LLMProvider | None, str | None]:
    """The LLM the project's policy asks for, or None and why not."""
    if llm.provider is LLMProviderName.NONE:
        return None, None
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None, "the policy enables the LLM but ANTHROPIC_API_KEY is not set; it is off"
    from plugins.llm.anthropic import AnthropicProvider  # lazily: needs the SDK and a key

    return (AnthropicProvider(llm.model) if llm.model else AnthropicProvider()), None


class TrustChain:
    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        llm: LLMProvider | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.paths = ProjectPaths(root)
        self.paths.ensure()
        self.policy = load_policy(self.paths.policy)
        self.packs = Packs(self.policy)
        self.clock = clock
        self.notes: tuple[str, ...] = ()
        if llm is None:
            llm, why = provider_from_policy(self.policy.llm)
            self.notes = (why,) if why else ()
        self.db = Database.at(str(self.paths.db))
        self.store = SqlEvidenceStore(self.db)
        self.repo = GraphRepository(self.db, clock=clock)
        self.events = EventStore(self.db, clock=clock)
        self.llm = CachedLLM(llm, SqlLLMCache(self.db)) if llm is not None else None
        self.secrets = secret_patterns(self.packs.policies)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> TrustChain:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ lookups

    def resolve(self, audit_id: str) -> str:
        """The full trace ID for an ID or a unique prefix of one (at least 8 characters)."""
        ids = self.repo.trace_ids()
        if audit_id in ids:
            return audit_id
        matches = [i for i in ids if len(audit_id) >= 8 and i.startswith(audit_id)]
        if len(matches) == 1:
            return matches[0]
        why = "matches several audits" if matches else "is not an audit of this project"
        raise TrustChainError(f"{audit_id} {why}")

    def state(self, audit_id: str) -> AuditState:
        trace_id = self.resolve(audit_id)
        return fold(self.repo.load_trace(trace_id), self.events.of(trace_id))

    def states(self) -> list[AuditState]:
        events = self.events.all()
        return [fold(self.repo.load_trace(t), events.get(t, ())) for t in self.repo.trace_ids()]

    def label(self, trace: AuditTrace) -> Callable[[str], str | None]:
        """Where a trace's evidence comes from, for people: 'path lines=3-5'."""
        sources = {s.id: s for s in trace.sources}
        names: dict[str, str] = {}
        for s in trace.sources:
            names[s.id] = s.uri or s.source_type
        for e in trace.evidence:
            s = sources.get(e.provenance.source_id)
            names[e.id] = f"{(s.uri or s.source_type) if s else '?'} {e.provenance.locator}"
        unreadable = trace.proposal.context.get("unreadable_citations") or {}
        if isinstance(unreadable, dict):
            names.update({k: str(v) for k, v in unreadable.items()})
        return names.get

    def corrections(self, trace: AuditTrace) -> tuple[Correction, ...]:
        computed = compute_corrections(trace, describe=self.label(trace))
        if self.llm is not None and self.policy.llm.reword and computed:
            return reword_corrections(computed, self.llm, trace_id=trace.trace_id).corrections
        return computed

    # ------------------------------------------------------------------ records

    def render(self, state: AuditState) -> str:
        folder = self.paths.folder(state.visibility)
        other = self.paths.folder(
            Visibility.SHARED if state.visibility is Visibility.PRIVATE else Visibility.PRIVATE
        )
        md = write_records(folder, other, state, self.corrections(state.trace),
                           self.label(state.trace))  # fmt: skip
        self.render_indexes()
        return md.relative_to(self.paths.root).as_posix()

    def render_indexes(self) -> None:
        states = self.states()
        for v in Visibility:
            folder = self.paths.folder(v)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "INDEX.md").write_text(
                render_index([s for s in states if s.visibility is v], v), encoding="utf-8"
            )

    def rebuild_records(self) -> int:
        """Re-render every record from the database (e.g. after records were deleted)."""
        states = self.states()
        for s in states:
            self.render(s)
        return len(states)

    # ------------------------------------------------------------------ submit

    def submit(
        self, sub: Submission, *, agent_id: str = "agent", agent_version: str = "unknown"
    ) -> SubmitResult:
        revised: AuditState | None = None
        if sub.revises is not None:
            revised = self.state(sub.revises)
            if revised.status not in (Status.PENDING, Status.BLOCKED, Status.REJECTED):
                raise TrustChainError(
                    f"{revised.audit_id} is {revised.status.value}; only a pending, blocked or "
                    "rejected decision can be revised"
                )
            sub = sub.model_copy(update={"revises": revised.audit_id})
        vpack = self.packs.verification.for_task(sub.kind.value)
        assert vpack is not None  # every decision kind is covered by the decision pack
        collected = Collector(self.paths.root, self.policy, vpack, self.clock).collect(
            sub, agent_id=agent_id, agent_version=agent_version
        )
        for ext in collected.extractions:
            self.store.ingest(ext)
        llm = self.llm
        pipeline = default_pipeline(
            self.store,
            policies=self.packs.policies,
            packs=self.packs.verification,
            reliability=self.packs.priors,
            free_text=LLMEntailmentVerifier(llm) if llm and self.policy.llm.verify else None,
            reviewer=LLMReviewer(llm) if llm and self.policy.llm.review else None,
            clock=self.clock,
            artifacts=SqlArtifactStore(self.db),
        )
        trace = pipeline.audit(collected.proposal).trace
        self.repo.save(trace)
        visibility, actor, reasons = classify(sub, collected, self.policy, self.secrets)
        self.events.append(trace.trace_id, VisibilityChange(visibility=visibility, actor=actor,
                                                            reasons=reasons))  # fmt: skip
        if revised is not None:
            self.events.append(revised.audit_id, Superseded(by_trace_id=trace.trace_id))
            self.render(self.state(revised.audit_id))
        state = self.state(trace.trace_id)
        record = self.render(state)
        notes = list(self.notes)
        notes += [f"could not read {p}" for p in collected.problems]
        return SubmitResult(state, self.corrections(trace), record, tuple(notes))

    # ------------------------------------------------------------------ after the verdict

    def decide(
        self,
        audit_id: str,
        choice: HumanChoice,
        *,
        channel: ApprovalChannel,
        actor: str,
        note: str | None = None,
    ) -> AuditState:
        state = self.state(audit_id)
        if state.status is not Status.PENDING:
            raise TrustChainError(
                f"{state.audit_id} is {state.status.value}, not pending: nothing to " + choice.value
            )
        self.events.append(
            state.audit_id,
            HumanDecision(choice=choice, channel=channel, actor=actor, note=note or None),
        )
        state = self.state(state.audit_id)
        self.render(state)
        return state

    def set_visibility(
        self, audit_id: str, visibility: Visibility, *, actor: VisibilityActor, reason: str
    ) -> AuditState:
        state = self.state(audit_id)
        if visibility is Visibility.SHARED and actor is not VisibilityActor.USER:
            raise TrustChainError("only a person can share a record (make it less private)")
        if state.visibility is visibility:
            return state
        self.events.append(
            state.audit_id,
            VisibilityChange(visibility=visibility, actor=actor, reasons=(reason,)),
        )
        state = self.state(state.audit_id)
        self.render(state)
        return state

    def report_outcome(
        self,
        audit_id: str,
        status: OutcomeStatus,
        *,
        reported_by: OutcomeReporter,
        note: str | None = None,
    ) -> AuditState:
        state = self.state(audit_id)
        self.events.append(
            state.audit_id,
            OutcomeNote(status=status, reported_by=reported_by, note=note or None),
        )
        state = self.state(state.audit_id)
        self.render(state)
        return state

    def pending(self) -> list[AuditState]:
        return [s for s in self.states() if s.status is Status.PENDING]

    def verify(self) -> bool:
        return verify_log(self.db).ok


def may_proceed(state: AuditState) -> bool:
    """Whether the agent may act on the decision now."""
    return state.status is Status.APPROVED


def verdict_line(state: AuditState) -> str:
    vd = state.trace.verdict
    what = {
        VerdictCode.ALLOW: "approved automatically",
        VerdictCode.ALLOW_WITH_WARNINGS: "allowed with warnings; a person must approve it",
        VerdictCode.ESCALATE_TO_HUMAN: "escalated; a person must decide",
        VerdictCode.BLOCK: "blocked; fix the corrections and resubmit",
    }[vd.code]
    return f"{vd.code.value.upper()}: {what}. Status {state.status.value}."
