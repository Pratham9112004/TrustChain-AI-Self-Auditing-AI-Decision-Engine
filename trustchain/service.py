"""The TrustChain service for one project: submit, answer, share, report (ADR-058/059).

Every integration (the MCP server, the CLI) goes through this class, so each path
writes the same database, events and records:

- ``submit`` collects the evidence, audits the decision with the project's effective
  packs, stores the trace (logged), records its visibility (logged), supersedes the
  audit it revises (logged), computes corrections, and writes the readable record;
- ``decide`` records a person's approval or rejection of a pending audit;
- ``share`` / ``make_private`` move a record between ``shared/`` and ``private/``;
- ``report_outcome`` records what later happened to a decision; a person's report on a
  decision that went ahead is also learned from (ADR-067): calibration, and source
  reliability when the person names revealed facts;
- ``call_event`` / ``gated_calls`` / ``approved_for`` keep the history of the concrete
  tool call an audit gated (ADR-065).

Audits use the reliability registry learned so far, so outcomes change future
confidence. The service never commits anything to git.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property

from sqlalchemy import select

from core.contracts import (
    ApprovalChannel,
    AuditEvent,
    AuditTrace,
    Correction,
    HumanChoice,
    HumanDecision,
    OutcomeNote,
    OutcomeReport,
    OutcomeReporter,
    OutcomeStatus,
    Superseded,
    ToolCallEvent,
    ToolCallStage,
    VerdictCode,
    Visibility,
    VisibilityActor,
    VisibilityChange,
)
from core.corrections import compute_corrections, reword_corrections
from core.engine import default_pipeline
from core.engine.artifacts import SqlArtifactStore
from core.evidence import SqlEvidenceStore
from core.feedback import DuplicateOutcomeError, LearningLoop
from core.graph import GraphRepository
from core.ledger import CaptureStore, EventStore, verify_log
from core.review import LLMReviewer
from core.storage import Database
from core.storage import schema as tables
from core.verification.llm import CachedLLM, LLMEntailmentVerifier, LLMProvider, SqlLLMCache
from plugins.outcomes import default_outcome_adapters
from plugins.outcomes.decision import GOING_AHEAD_WAS, DecisionOutcomeAdapter
from trustchain.collect import Collector
from trustchain.commands import action_key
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


@dataclass(frozen=True)
class OutcomeReceipt:
    state: AuditState
    learned: bool
    why: str
    """Why the outcome was or was not learned from, for people."""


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
        self.captures = CaptureStore(self.db, clock=clock)
        self.llm = CachedLLM(llm, SqlLLMCache(self.db)) if llm is not None else None
        self.secrets = secret_patterns(self.packs.policies)

    @cached_property
    def learning(self) -> LearningLoop:
        """The learning loop over this project's audits, starting from the pack's priors."""
        return LearningLoop(
            self.repo,
            self.packs.priors,
            default_outcome_adapters(),
            packs=self.packs.verification,
            clock=self.clock,
        )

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
                           self.label(state.trace), self.learning_lines(state))  # fmt: skip
        self.render_indexes()
        return md.relative_to(self.paths.root).as_posix()

    def learning_lines(self, state: AuditState) -> list[str]:
        """What learning says about this audit: its calibrated confidence, if a model is
        active, and whether its outcome was learned from."""
        lines: list[str] = []
        model = self.learning.calibration()
        raw = state.trace.verdict.confidence.overall
        if model is not None and model.active:
            p = model.predict(raw)
            lines.append(
                f"Calibrated from {model.n} outcomes ({model.method.value}, model "
                f"`{model.version}`): a confidence of {raw:.2f} has turned out right "
                f"{p:.0%} of the time. Advisory; the verdict does not use it."
            )
        else:
            lines.append(
                "Not calibrated yet: too few judged outcomes. The confidence above is a "
                "heuristic score, not a probability."
            )
        for record in self.learning.records():
            if record.trace_id == state.audit_id:
                judged = {True: "right", False: "wrong", None: "not judged"}[
                    record.proposal_correct
                ]
                checks = len(record.source_checks)
                lines.append(
                    f"Its outcome was learned from (`{record.id}`): going ahead was {judged}"
                    + (f"; {checks} source statement(s) checked." if checks else ".")
                )
        return lines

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
        collected = Collector(
            self.paths.root, self.policy, vpack, self.clock, captures=self.captures
        ).collect(sub, agent_id=agent_id, agent_version=agent_version)
        for ext in collected.extractions:
            self.store.ingest(ext)
        llm = self.llm
        pipeline = default_pipeline(
            self.store,
            policies=self.packs.policies,
            packs=self.packs.verification,
            reliability=self.learning.registry(),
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
        notes += list(collected.notes)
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
        facts: Mapping[str, object] | None = None,
    ) -> OutcomeReceipt:
        """Record what happened to a decision. A person's report about a decision that
        went ahead is also learned from (ADR-067); an agent's never is: an agent judging
        its own decisions is not independent."""
        state = self.state(audit_id)
        # learn first: a report the learning loop refuses (a bad fact) records nothing
        learned, why = self._learn(state, status, reported_by, facts or {})
        self.events.append(
            state.audit_id,
            OutcomeNote(status=status, reported_by=reported_by, note=note or None),
        )
        state = self.state(state.audit_id)
        self.render(state)
        return OutcomeReceipt(state, learned, why)

    def _learn(
        self,
        state: AuditState,
        status: OutcomeStatus,
        reported_by: OutcomeReporter,
        facts: Mapping[str, object],
    ) -> tuple[bool, str]:
        if reported_by is not OutcomeReporter.USER:
            return False, (
                "recorded; not learned from, because only a person's report is "
                "(`trustchain outcome`)"
            )
        if status.value not in GOING_AHEAD_WAS:
            return False, "recorded; an outcome of 'other' says nothing to learn from"
        if state.status is not Status.APPROVED:
            return False, (
                f"recorded; not learned from, because the decision is {state.status.value} "
                "and never went ahead"
            )
        report = OutcomeReport(
            trace_id=state.audit_id,
            adapter=DecisionOutcomeAdapter.name,
            payload={"status": status.value, "revealed_facts": dict(facts)},
            observed_at=self.clock(),
            reported_by="user",
        )
        try:
            result = self.learning.record(report)
        except DuplicateOutcomeError:
            return False, "recorded; an earlier outcome of this audit was already learned from"
        except ValueError as exc:  # a revealed fact the audit can't take
            raise TrustChainError(f"the outcome can't be learned from: {exc}") from None
        checks = len(result.record.source_checks)
        return True, (
            f"learned from (`{result.record.id}`)"
            + (f"; {checks} source statement(s) checked" if checks else "")
        )

    def pending(self) -> list[AuditState]:
        return [s for s in self.states() if s.status is Status.PENDING]

    # ------------------------------------------------------------------ gated tool calls

    def call_event(
        self,
        audit_id: str,
        stage: ToolCallStage,
        call_id: str,
        *,
        session: str | None = None,
        detail: str | None = None,
        render: bool = True,
    ) -> AuditState:
        """Record what became of the tool call an audit gated (ADR-065)."""
        state = self.state(audit_id)
        self.events.append(
            state.audit_id,
            ToolCallEvent(call_id=call_id, stage=stage, session=session, detail=detail or None),
        )
        state = self.state(state.audit_id)
        if render:
            self.render(state)
        return state

    def gated_calls(self) -> dict[str, list[AuditEvent]]:
        """Every gated tool call's events (``tool_call`` events), by call ID, in order."""
        with self.db.engine.connect() as conn:
            rows = conn.execute(
                select(tables.audit_events.c.trace_id, tables.audit_events.c.json)
                .where(tables.audit_events.c.kind == "tool_call")
                .order_by(tables.audit_events.c.trace_id, tables.audit_events.c.seq)
            ).all()
        out: dict[str, list[AuditEvent]] = {}
        for r in rows:
            ev = AuditEvent.model_validate_json(r.json)
            assert isinstance(ev.body, ToolCallEvent)
            out.setdefault(ev.body.call_id, []).append(ev)
        for evs in out.values():
            evs.sort(key=lambda e: (e.at, e.seq))
        return out

    def action_states(self, key: str) -> list[AuditState]:
        """Audits of an action with this fingerprint, newest first."""
        found = []
        for s in self.states():
            a = s.trace.proposal.action
            if a is None:
                continue
            base = a.cwd or a.workspace or str(self.paths.root)
            if action_key(a.tool, a.command, a.paths, a.content, base) == key:
                found.append(s)
        found.sort(key=lambda s: (s.trace.proposal.submitted_at, s.audit_id), reverse=True)
        return found

    def approved_for(self, key: str) -> AuditState | None:
        """An audit a *person* approved for exactly this tool call, not yet used."""
        for s in self.action_states(key):
            if s.status is Status.APPROVED and s.decided_by != "auto" and not s.ran:
                return s
        return None

    def verify(self) -> bool:
        return verify_log(self.db).ok


def may_proceed(state: AuditState) -> bool:
    """Whether the agent may act on the decision now."""
    return state.status is Status.APPROVED


def brief(state: AuditState, tc: TrustChain, limit: int = 1800) -> str:
    """A short account of an audit for a prompt or a hook message: the verdict, what the
    decision is, the findings and where the full record is."""
    t = state.trace
    lines = [f"TrustChain audit {state.audit_id}: {state.title}", verdict_line(state)]
    if t.summary is not None:
        lines += ["", t.summary.text[:600]]
    corrections = tc.corrections(t)
    if corrections:
        lines += ["", "Findings:"]
        lines += [f"- {c.severity.value}: {c.instruction[:240]}" for c in corrections[:6]]
    where = (tc.paths.folder(state.visibility) / f"{state.audit_id}.md").relative_to(tc.paths.root)
    lines += ["", f"Full audit: {where.as_posix()}"]
    text = "\n".join(lines)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def verdict_line(state: AuditState) -> str:
    vd = state.trace.verdict
    what = {
        VerdictCode.ALLOW: "approved automatically",
        VerdictCode.ALLOW_WITH_WARNINGS: "allowed with warnings; a person must approve it",
        VerdictCode.ESCALATE_TO_HUMAN: "escalated; a person must decide",
        VerdictCode.BLOCK: "blocked; fix the corrections and resubmit",
    }[vd.code]
    return f"{vd.code.value.upper()}: {what}. Status {state.status.value}."
