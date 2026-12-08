"""The attribution engine: counterfactual replays of judged audits (ADR-041 to ADR-044).

For each judged audit that cost regret, or whose proposal was wrong:

1. **Faithfulness.** The audit is replayed from ``observe`` with nothing changed; it must
   give the stored verdict, or no counterfactual of it is trusted.
2. **Players** (interventions), from the outcome and the trace:
   - each source a revealed fact refutes: correct its excerpts. If another source in
     the case already stated the true value and the conflict detector recorded the
     disagreement, the truth was in the graph: UNRESOLVED_CONFLICT; else BAD_EVIDENCE;
   - each decisive field the outcome revealed but the case file lacked: supply it
     (MISSING_EVIDENCE);
   - the best **admissible** policy variant that lowers this audit's regret
     (POLICY_GAP; admissible = it saves regret over the rest of the history);
   - gating on the **calibrated** probability (the model in force when the audit was
     decided) instead of the raw score: the raw threshold that is equivalent to the
     pack's threshold on the probability scale (MISCALIBRATION);
   - in a simulator, the reference agent's proposal (AGENT_REASONING_ERROR).
3. **Verdict game.** Every coalition of players is replayed with the agent's proposal
   held fixed (except the reference-agent player); its value is the realized regret.
   Shapley values give each player's share; what remains with every player applied is
   IRREDUCIBLE_NOISE.
4. **Proposal game** (wrong proposals, caught or not). With an agent replay hook, the
   agent is re-run on the counterfactual evidence; the agent player is the reference
   agent (simulator) or "obey the policy on these facts" (production). Without a hook,
   the trace is read instead (``trace_rules``): a proposal that still violates a hard
   rule once the facts are corrected is the agent's error; a claim its own evidence
   contradicted is a misreport; otherwise the refuted or missing evidence it relied on;
   otherwise noise.

Nothing here knows a domain: the field map, the policy pack, the outcome adapter and the
reference supply everything domain-specific.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import combinations

from core.attribution.counterfactual import (
    Change,
    CounterfactualRunner,
    EvidenceEdit,
    apply_edits,
    rewrite,
    supply,
)
from core.attribution.reference import AttributionReference, ProductionReference
from core.attribution.settings import AttributionRegistry, AttributionSettings
from core.attribution.store import AttributionStore
from core.attribution.variants import (
    HistoryCase,
    PolicyVariant,
    VariantScores,
    backtest,
    generate_variants,
)
from core.contracts import (
    ActionRule,
    AttributedCause,
    AttributionGame,
    AuditTrace,
    BlockerCode,
    CalibrationModel,
    CauseDetail,
    Coalition,
    Concern,
    Decision,
    DecisionCorrectness,
    DecisionProposal,
    ErrorAttribution,
    ErrorCategory,
    FeedbackRecord,
    ForbiddenRule,
    HumanApprovalRule,
    IdPrefix,
    Outcome,
    Player,
    PolicyResult,
    PolicyRule,
    ProposalMethod,
    RegretCosts,
    VariantBacktest,
    Verdict,
    VerdictCode,
    VerificationStatus,
    make_id,
)
from core.contracts.attribution import MAX_PLAYERS, causes_from_game, rank
from core.contracts.common import ScalarValue
from core.engine import AuditPipeline
from core.engine.context import AuditContext
from core.feedback import LearningLoop
from core.feedback.adapter import OutcomeAdapter
from core.feedback.checks import check_sources
from core.policy.evaluate import evaluate_policy
from core.verification.matching import Agreement, compare, infer_spec
from core.verification.pack import VerificationPack
from core.verification.usable import UsableClaims

METHOD = "counterfactual_shapley"
METHOD_VERSION = "1.0.0"

#: Precision of the raw-score threshold found by bisection.
THRESHOLD_PRECISION = 1e-6


class AttributionError(RuntimeError):
    """An audit that cannot be attributed (e.g. its replay does not reproduce it)."""


class _Mandated(Exception):
    """A right proposal the policy itself sends to a person: by design, not an error."""


#: Rule kinds that put a decision in a person's hands whatever the facts: a decision
#: the agent may not take alone (``forbidden``), a case above a limit (``human_approval``)
#: or a risky action (``action``).
MANDATING_RULES = (ForbiddenRule, HumanApprovalRule, ActionRule)


def mandated(trace: AuditTrace) -> bool:
    """Is every blocker of the verdict a mandating rule? Then blocking or escalating a
    right proposal is the policy working as designed (hard constraints are never
    second-guessed, principle 4), not a needless block or escalation."""
    return mandated_by(trace.verdict, trace.policy_rules, trace.policy_results)


def mandated_by(
    verdict: Verdict, rules_in_force: Sequence[PolicyRule], results: Sequence[PolicyResult]
) -> bool:
    """``mandated`` for a verdict and the rules and results that produced it."""
    blockers = verdict.blockers
    if not blockers:
        return False
    rules = {r.id: r for r in rules_in_force}
    rule_of = {p.id: rules.get(p.rule_id) for p in results}
    return all(
        b.code in (BlockerCode.POLICY_DENY, BlockerCode.POLICY_ESCALATE)
        and isinstance(rule_of.get(b.subject or ""), MANDATING_RULES)
        for b in blockers
    )


def _utcnow() -> datetime:
    return datetime.now(UTC)


def correctness(decision: Decision, correct: bool) -> DecisionCorrectness:
    if decision is Decision.APPROVE:
        return DecisionCorrectness.CORRECT_APPROVE if correct else DecisionCorrectness.FALSE_APPROVE
    if decision is Decision.DENY:
        return DecisionCorrectness.CORRECT_DENY if correct else DecisionCorrectness.FALSE_DENY
    raise AttributionError("an escalation proposal is not judged, so it is not attributed")


def verdict_correctness(code: VerdictCode, proposal: DecisionCorrectness) -> DecisionCorrectness:
    if code is VerdictCode.BLOCK:
        return DecisionCorrectness.BLOCKED
    if code is VerdictCode.ESCALATE_TO_HUMAN:
        return DecisionCorrectness.ESCALATED
    return proposal


def raw_threshold(model: CalibrationModel, threshold: float) -> float | None:
    """The raw score at which the calibrated probability reaches ``threshold``.

    Where the calibration map is non-decreasing, "calibrated(raw) >= threshold" is the
    same gate as "raw >= this": 1.0 if no raw score reaches it, 0.0 if every one does.
    A Platt fit with a negative slope (higher raw scores turned out right *less* often)
    is decreasing. If it is below the threshold everywhere (or above it everywhere) the
    gate is still 1.0 (or 0.0); if it crosses the threshold, no raw threshold is the same
    gate, so None (no MISCALIBRATION player: the score's ranking itself is broken, which
    a threshold cannot repair).
    """

    def p(x: float) -> float:
        out = model.predict(x)
        assert out is not None, "only an active model is inverted"
        return out

    if p(1.0) < p(0.0):
        if p(0.0) < threshold:
            return 1.0
        if p(1.0) >= threshold:
            return 0.0
        return None
    if p(1.0) < threshold:
        return 1.0
    if p(0.0) >= threshold:
        return 0.0
    lo, hi = 0.0, 1.0
    while hi - lo > THRESHOLD_PRECISION:
        mid = (lo + hi) / 2
        if p(mid) >= threshold:
            hi = mid
        else:
            lo = mid
    return round(hi, 6)


def decisive_fields(pack: VerificationPack | None, rules_reads: Sequence[str]) -> set[str]:
    """Fields a decision can turn on: read by a rule (or feeding one through a
    derivation), or material in the verification pack."""
    todo = list(rules_reads)
    out: set[str] = set()
    while todo:
        f = todo.pop()
        if f in out:
            continue
        out.add(f)
        if pack is not None:
            todo += [i for d in pack.derivations.values() if d.output == f for i in d.inputs]
    if pack is not None:
        out |= {f for f, s in pack.fields.items() if s.material is not None}
    return out


def _agree(pack: VerificationPack | None, f: str, a: ScalarValue, b: ScalarValue) -> bool:
    spec = (pack.field(f) if pack is not None else None) or infer_spec(b)
    return compare(a, b, spec).agreement is Agreement.AGREE


def _split(n: int) -> list[float]:
    """``n`` equal weights summing to exactly 1 at the contract's precision."""
    w = round(1.0 / n, 6)
    return [w] * (n - 1) + [round(1.0 - w * (n - 1), 6)]


@dataclass(frozen=True)
class Spec:
    """A player and the change it makes to a replay."""

    player: Player
    edit: EvidenceEdit | None = None
    variant: PolicyVariant | None = None
    threshold: float | None = None
    agent: bool = False

    @property
    def key(self) -> str:
        """The player's ID, plus the variant: candidate policies share the ID ``policy``."""
        return self.player.id if self.variant is None else f"{self.player.id}={self.variant.id}"


@dataclass(frozen=True)
class Skipped:
    trace_id: str
    reason: str


@dataclass
class AttributionBatch:
    attributions: list[ErrorAttribution] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    correct: int = 0  # judged audits with nothing to attribute
    mandated: int = 0  # right proposals the policy itself sends to a person (not an error)
    stored: int = 0
    history: int = 0
    backtests: dict[str, dict[str, VariantScores]] = field(default_factory=dict)


@dataclass
class _Batch:
    """State shared by every attribution of one run."""

    records: dict[str, FeedbackRecord]
    history: dict[str, list[HistoryCase]]  # by task kind
    backtests: dict[str, dict[str, VariantScores]]  # task kind -> variant id -> scores
    models: dict[str, CalibrationModel]  # trace ID -> the model in force when decided


class AttributionEngine:
    def __init__(
        self,
        loop: LearningLoop,
        pipeline_for: Callable[[AuditTrace], AuditPipeline],
        *,
        settings: AttributionRegistry | None = None,
        reference: AttributionReference | None = None,
        store: AttributionStore | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        """``pipeline_for(trace)`` rebuilds the pipeline that made a stored audit (for
        example ``cli.catalog.pipeline_for``); its versions are checked by the
        faithfulness replay. ``store`` keeps the attributions (None: not stored)."""
        self.loop = loop
        self.repo = loop.repository
        self._pipeline_for = pipeline_for
        self.settings = settings or AttributionRegistry()
        self.reference: AttributionReference = reference or ProductionReference()
        self.store = store
        self._clock = clock
        self._pipelines: dict[str, AuditPipeline] = {}
        self._runners: dict[str, CounterfactualRunner] = {}
        self._traces: dict[str, AuditTrace] = {}
        self._usables: dict[str, UsableClaims] = {}

    # ------------------------------------------------------------------ plumbing

    def _trace(self, trace_id: str) -> AuditTrace:
        if trace_id not in self._traces:
            self._traces[trace_id] = self.repo.load_trace(trace_id)
        return self._traces[trace_id]

    def _runner(self, trace: AuditTrace) -> CounterfactualRunner:
        if trace.trace_id not in self._runners:
            key = trace.component_versions.model_dump_json()
            if key not in self._pipelines:
                self._pipelines[key] = self._pipeline_for(trace)
            self._runners[trace.trace_id] = CounterfactualRunner(trace, self._pipelines[key])
        return self._runners[trace.trace_id]

    def _adapter(self, record: FeedbackRecord) -> OutcomeAdapter:
        return self.loop.adapters.get(record.adapter.split("@", 1)[0])

    def _rerun_rules(
        self, trace: AuditTrace, variant: PolicyVariant, rules: tuple[PolicyRule, ...]
    ) -> VerdictCode:
        """The verdict under a policy variant. A changed rule (same ID, same fields) that
        gives the stored rule's status and effect changes nothing downstream, so only
        that one rule is evaluated; otherwise the audit is replayed from policy."""
        runner = self._runner(trace)
        if not variant.adds and variant.rule.reads == next(
            r.reads for r in trace.policy_rules if r.id == variant.rule_id
        ):
            old = next((r for r in trace.policy_results if r.rule_id == variant.rule_id), None)
            if old is not None:
                (new,) = evaluate_policy(
                    (variant.rule,),
                    proposal=trace.proposal,
                    sources=trace.sources,
                    usable=self._usable(trace),
                    conflicts=trace.conflicts,
                    proposal_hash=trace.proposal_hash,
                )
                if (new.status, new.effect) == (old.status, old.effect):
                    return trace.verdict.code
            ctx = runner.run(Change(rules=rules, same_reads=True))
        else:
            ctx = runner.run(Change(rules=rules))
        assert ctx.verdict is not None
        return ctx.verdict.code

    def _usable(self, trace: AuditTrace) -> UsableClaims:
        if trace.trace_id not in self._usables:
            t = trace
            self._usables[t.trace_id] = UsableClaims(
                t.proposal, t.observations, t.verifications, t.evidence, t.sources
            )
        return self._usables[trace.trace_id]

    def _prepare(self) -> _Batch:
        records = {r.trace_id: r for r in self.loop.records()}
        history: dict[str, list[HistoryCase]] = {}
        for rec in records.values():
            if rec.proposal_correct is None:
                continue
            trace = self._trace(rec.trace_id)
            p = self.reference.p_correct(trace, trace.proposal.proposed_decision)
            history.setdefault(trace.proposal.task.kind, []).append(
                HistoryCase(trace, rec.proposal_correct, p)
            )
        backtests: dict[str, dict[str, VariantScores]] = {}
        for kind, cases in sorted(history.items()):
            runner = self._runner(cases[0].trace)
            s = self.settings.for_task(kind)
            variants = generate_variants(runner.policy, runner.pack, s.variants)
            backtests[kind] = backtest(variants, cases, self._rerun_rules, {kind: s.regret})
        return _Batch(records, history, backtests, self.loop.calibration_in_force())

    # ------------------------------------------------------------------ runs

    def run(self, trace_ids: Sequence[str] | None = None, *, save: bool = True) -> AttributionBatch:
        """Attribute the given audits (default: every audit with an outcome).

        ``save`` stores each attribution if the engine has a store (without one it is a
        dry run); an identical one already stored is not stored twice."""
        batch = self._prepare()
        out = AttributionBatch(
            history=sum(len(v) for v in batch.history.values()), backtests=batch.backtests
        )
        ids = list(trace_ids) if trace_ids is not None else list(batch.records)
        for trace_id in ids:
            try:
                attribution = self._attribute(trace_id, batch)
            except AttributionError as exc:
                out.skipped.append(Skipped(trace_id, str(exc)))
                continue
            except _Mandated:
                out.mandated += 1
                continue
            if attribution is None:
                out.correct += 1
                continue
            out.attributions.append(attribution)
            if save and self.store is not None and self.store.add(attribution):
                out.stored += 1
        return out

    def attribute(self, trace_id: str) -> ErrorAttribution | None:
        """One audit's attribution: None if it cost nothing and its proposal was right, or
        if the policy itself mandated sending a right proposal to a person. Not stored."""
        try:
            return self._attribute(trace_id, self._prepare())
        except _Mandated:
            return None

    # ------------------------------------------------------------------ one audit

    def _attribute(self, trace_id: str, batch: _Batch) -> ErrorAttribution | None:
        record = batch.records.get(trace_id)
        if record is None:
            raise AttributionError("the audit has no outcome yet")
        if record.proposal_correct is None:
            raise AttributionError("the outcome does not judge this proposal (an escalation)")
        trace = self._trace(trace_id)
        settings = self.settings.for_task(trace.proposal.task.kind)
        costs = settings.regret
        correct = record.proposal_correct
        regret = costs.regret(trace.verdict.code, correct)
        if regret == 0 and correct:
            return None
        if correct and mandated(trace):
            raise _Mandated
        outcome = next(
            (o for o in self.repo.load_outcomes(trace_id) if o.id == record.outcome_id), None
        )
        if outcome is None:
            raise AttributionError(f"outcome {record.outcome_id} is not stored")
        case = _Case(self, trace, record, outcome, settings, batch)
        return case.attribution(regret)


class _Case:
    """The attribution of one audit."""

    def __init__(
        self,
        engine: AttributionEngine,
        trace: AuditTrace,
        record: FeedbackRecord,
        outcome: Outcome,
        settings: AttributionSettings,
        batch: _Batch,
    ) -> None:
        self.engine = engine
        self.trace = trace
        self.record = record
        self.outcome = outcome
        self.settings = settings
        self.costs: RegretCosts = settings.regret
        self.batch = batch
        self.reference = engine.reference
        self.runner = engine._runner(trace)
        self.pack = self.runner.pack
        self.adapter = engine._adapter(record)
        # keyed by concern and the specs' keys (not just player IDs: see Spec.key)
        self._memo: dict[tuple[str, tuple[str, ...]], Coalition] = {}
        baseline = self.runner.run(Change(evidence=trace.evidence))
        assert baseline.verdict is not None
        if baseline.verdict.code is not trace.verdict.code:
            raise AttributionError(
                f"the replay gives {baseline.verdict.code}, the audit {trace.verdict.code}: "
                "its pipeline is not the one that audited it"
            )
        self.facts = dict(self.reference.facts(trace, outcome))

    # ------------------------------------------------------------------ judging

    def judge(self, proposal: DecisionProposal) -> bool | None:
        """Was ``proposal`` (the audited one, a re-run or a reference agent's) right?

        The audited proposal keeps the judgement recorded with its outcome. Any other
        proposal is judged by its content if the outcome adapter can do that
        (``judge_proposal``: a sent answer is right or wrong by what it says), else by
        its decision alone: the audited proposal's decision gets the recorded judgement,
        another decision ``judge_decision``.
        """
        stored = self.trace.proposal
        if proposal == stored:
            return self.record.proposal_correct
        by_content = getattr(self.adapter, "judge_proposal", None)
        if by_content is not None:
            return by_content(proposal, self.outcome)
        decision = proposal.proposed_decision
        if decision is stored.proposed_decision:
            return self.record.proposal_correct
        judge = getattr(self.adapter, "judge_decision", None)
        return judge(decision, self.outcome) if judge is not None else None

    # ------------------------------------------------------------------ players

    def evidence_specs(self) -> list[Spec]:
        """One player per source a revealed fact refutes."""
        t = self.trace
        if self.pack is None:
            return []
        checks = [c for c in check_sources(t, self.facts, self.pack) if not c.correct]
        observations = {o.id: o for o in t.observations}
        evidence = {e.id: e for e in t.evidence}
        out: list[Spec] = []
        for source_id in sorted({c.source_id for c in checks}):
            mine = [c for c in checks if c.source_id == source_id]
            source_type = mine[0].source_type
            replaced: dict[str, object] = {}
            for c in mine:
                for eid in observations[c.observation_id].evidence_ids:
                    ev = replaced.get(eid) or evidence[eid]
                    new = rewrite(ev, c.field, c.actual, self.pack, source_type)  # type: ignore[arg-type]
                    if new is not None:
                        replaced[eid] = new
            if not replaced:
                continue  # the field map cannot restate this source's excerpts
            c0 = mine[0]
            conflict = self._conflict_with_truth(c0.field, c0.actual, source_id)
            fields = ", ".join(sorted({c.field for c in mine}))
            told = "; ".join(f"{c.field} = {c.stated!r} (true: {c.actual!r})" for c in mine)
            if conflict is not None:
                detail = (
                    CauseDetail.CONFLICT_MISRESOLVED
                    if conflict.resolved
                    else CauseDetail.CONFLICT_UNRESOLVED
                )
                how = "settled toward it" if conflict.resolved else "left unresolved"
                player = Player(
                    id=f"evidence:{source_id}",
                    category=ErrorCategory.UNRESOLVED_CONFLICT,
                    detail=detail,
                    node_id=conflict.id,
                    source_type=source_type,
                    field=c0.field,
                    subject=source_id,
                    description=(
                        f"{source_type} stated {told}; another source in the case had the "
                        f"true value, and the conflict on {c0.field} was {how}."
                    ),
                )
            else:
                player = Player(
                    id=f"evidence:{source_id}",
                    category=ErrorCategory.BAD_EVIDENCE,
                    detail=CauseDetail.SOURCE_VALUE_WRONG,
                    node_id=source_id,
                    source_type=source_type,
                    field=c0.field,
                    subject=source_id,
                    description=f"{source_type} stated {told}; no source in the case had the "
                    f"true {fields}.",
                )
            out.append(Spec(player, edit=EvidenceEdit(replaced)))  # type: ignore[arg-type]
        return out

    def _conflict_with_truth(self, f: str, actual: ScalarValue, wrong_source: str):  # type: ignore[no-untyped-def]
        """The recorded conflict on ``f``, if another source stated the true value."""
        t = self.trace
        source_of = {e.id: e.provenance.source_id for e in t.evidence}
        truth_elsewhere = any(
            o.field == f
            and o.evidence_ids
            and all(source_of.get(e) != wrong_source for e in o.evidence_ids)
            and _agree(self.pack, f, o.value, actual)
            for o in t.observations
        )
        if not truth_elsewhere:
            return None
        return next((c for c in t.conflicts if f in c.fields), None)

    def missing_specs(self) -> list[Spec]:
        """One player per decisive field the outcome revealed and the case file lacked."""
        t = self.trace
        if self.pack is None:
            return []
        observed = {o.field for o in t.observations}
        decisive = decisive_fields(self.pack, [f for r in t.policy_rules for f in r.reads])
        missing_info = {m.field: m.id for m in t.missing_info}
        out: list[Spec] = []
        for f, value in sorted(self.facts.items()):
            if value is None or f in observed or f not in decisive or f not in self.pack.fields:
                continue
            for source in sorted(t.sources, key=lambda s: s.id):
                ev = supply(source, f, value, self.pack)
                if ev is None:
                    continue
                player = Player(
                    id=f"missing:{f}"[:64],
                    category=ErrorCategory.MISSING_EVIDENCE,
                    detail=CauseDetail.FIELD_ABSENT,
                    node_id=missing_info.get(f, source.id),
                    source_type=source.source_type,
                    field=f,
                    subject=f,
                    description=(
                        f"{f} was not in the case file; the outcome revealed {value!r}, which "
                        f"{source.source_type} could have stated."
                    ),
                )
                out.append(Spec(player, edit=EvidenceEdit({}, (ev,))))
                break
        return out

    def policy_spec(self, others: list[Spec]) -> tuple[Spec, VariantBacktest] | None:
        """The admissible policy variant that best lowers this audit's regret, if any."""
        kind = self.trace.proposal.task.kind
        scores = self.batch.backtests.get(kind, {})
        base = self.verdict_value([]).value
        rest = self.verdict_value(others).value if others else base
        best: tuple[tuple[float, float, str], Spec, VariantBacktest] | None = None
        for vid in sorted(scores):
            summary = scores[vid].summary(self.settings.admissibility, exclude=self.trace.trace_id)
            if not summary.admissible:
                continue
            variant = scores[vid].variant
            in_trace = any(r.id == variant.rule_id for r in self.trace.policy_rules)
            spec = Spec(
                Player(
                    id="policy",
                    category=ErrorCategory.POLICY_GAP,
                    detail=variant.detail,
                    node_id=variant.rule_id if in_trace else None,
                    subject=variant.id,
                    description=(
                        f"Policy variant: {variant.description} (backtest over "
                        f"{summary.history} judged audits: saves {summary.gain:g} regret, "
                        f"{summary.changed} verdict(s) changed)."
                    ),
                ),
                variant=variant,
            )
            if variant.apply(self.trace.policy_rules) is None:
                continue
            reduction = max(
                base - self.verdict_value([spec]).value,
                rest - self.verdict_value([*others, spec]).value,
            )
            if reduction <= 0:
                continue
            key = (-reduction, -summary.gain, vid)
            if best is None or key < best[0]:
                best = (key, spec, summary)
        return (best[1], best[2]) if best is not None else None

    def threshold_spec(self, others: list[Spec]) -> tuple[Spec | None, str | None, float | None]:
        """The calibrated-gate player, the model version and its raw threshold."""
        model = self.batch.models.get(self.trace.trace_id)
        if model is None or not model.active or self.runner.policy is None:
            return None, None, None
        version = model.version
        t = self.runner.threshold
        t_raw = raw_threshold(model, t)
        if t_raw is None:
            return None, None, None
        if abs(t_raw - t) <= THRESHOLD_PRECISION:
            return None, version, t_raw
        raw = self.trace.verdict.confidence.overall
        overstated = t_raw > t
        spec = Spec(
            Player(
                id="threshold",
                category=ErrorCategory.MISCALIBRATION,
                detail=(
                    CauseDetail.SCORE_OVERSTATED if overstated else CauseDetail.SCORE_UNDERSTATED
                ),
                node_id=self.trace.verdict.id,
                subject=f"escalation threshold {t:g} -> {t_raw:g}",
                description=(
                    f"Gating on the calibrated probability (model {version}) instead of the "
                    f"raw score: the threshold {t:g} on the probability scale is a raw score "
                    f"of {t_raw:g}; this audit's raw score was {raw:g} "
                    f"(calibrated {model.predict(raw):g})."
                ),
            ),
            threshold=t_raw,
        )
        if self._matters(spec, others, self.verdict_value):
            return spec, version, t_raw
        return None, version, t_raw

    def agent_spec(self, others: list[Spec], concern: Concern) -> Spec | None:
        """The agent player: the reference agent, or (proposal game, production) the
        agent obeying the policy on the counterfactual facts."""
        t = self.trace
        reference = self.reference.reference_proposal(t, t.evidence)
        if reference is not None:
            player = Player(
                id="agent",
                category=ErrorCategory.AGENT_REASONING_ERROR,
                detail=CauseDetail.REFERENCE_DISAGREES,
                node_id=t.proposal.id,
                subject=f"{t.proposal.agent_id}@{t.proposal.agent_version}",
                description=(
                    f"A reference agent proposes {reference.proposed_decision.value} on the "
                    f"same evidence; {t.proposal.agent_id}@{t.proposal.agent_version} proposed "
                    f"{t.proposal.proposed_decision.value}."
                ),
            )
        elif concern is Concern.PROPOSAL:
            player = Player(
                id="agent",
                category=ErrorCategory.AGENT_REASONING_ERROR,
                detail=CauseDetail.DECISION_AGAINST_POLICY,
                node_id=t.proposal.id,
                subject=f"{t.proposal.agent_id}@{t.proposal.agent_version}",
                description=(
                    f"{t.proposal.agent_id}@{t.proposal.agent_version} proposed an action the "
                    "policy's hard rules forbid on these facts; obeying them gives a denial."
                ),
            )
        else:
            return None
        spec = Spec(player, agent=True)
        value = self.verdict_value if concern is Concern.VERDICT else self.proposal_value
        return spec if self._matters(spec, others, value) else None

    @staticmethod
    def _matters(spec: Spec, others: list[Spec], value: Callable[[list[Spec]], Coalition]) -> bool:
        """Does the player change the value alone, or with every other player applied?"""
        return value([spec]).value != value([]).value or (
            bool(others) and value([*others, spec]).value != value(others).value
        )

    # ------------------------------------------------------------------ values

    def _evidence_for(self, specs: list[Spec]) -> tuple:  # type: ignore[type-arg]
        edits = [s.edit for s in specs if s.edit is not None]
        return apply_edits(self.trace.evidence, edits) if edits else self.trace.evidence

    def _policy_faithful(self, proposal: DecisionProposal, ctx: AuditContext) -> DecisionProposal:
        assert ctx.verdict is not None
        if proposal.proposed_decision is Decision.APPROVE and any(
            b.code is BlockerCode.POLICY_DENY for b in ctx.verdict.blockers
        ):
            return proposal.model_copy(update={"proposed_decision": Decision.DENY})
        return proposal

    def verdict_value(self, specs: list[Spec]) -> Coalition:
        """Regret of the audit with ``specs`` applied (the agent's proposal held fixed)."""
        key = ("verdict", tuple(sorted(s.key for s in specs)))
        if key in self._memo:
            return self._memo[key]
        players = tuple(sorted(s.player.id for s in specs))
        evidence = self._evidence_for(specs)
        proposal = self.trace.proposal
        if any(s.agent for s in specs):
            proposal = self.reference.reference_proposal(self.trace, evidence) or proposal
        variant = next((s.variant for s in specs if s.variant is not None), None)
        rules = variant.apply(self.trace.policy_rules) if variant is not None else None
        threshold = next((s.threshold for s in specs if s.threshold is not None), None)
        ctx = self.runner.run(
            Change(
                proposal=proposal if proposal is not self.trace.proposal else None,
                evidence=evidence if evidence is not self.trace.evidence else None,
                rules=rules,
                threshold=threshold,
            )
        )
        assert ctx.verdict is not None
        correct = self.judge(proposal)
        replay = Coalition(
            players=players,
            proposed_decision=proposal.proposed_decision,
            verdict=ctx.verdict.code,
            proposal_correct=correct,
            mandated=ctx.verdict.code is not VerdictCode.ALLOW
            and ctx.verdict.code is not VerdictCode.ALLOW_WITH_WARNINGS
            and mandated_by(ctx.verdict, ctx.policy_rules, ctx.policy_results),
            value=0.0,
        )
        out = replay.model_copy(update={"value": replay.regret(self.costs)})
        self._memo[key] = out
        return out

    def proposal_value(self, specs: list[Spec]) -> Coalition:
        """1 if the agent, re-run with ``specs`` applied, proposes a wrong decision."""
        key = ("proposal", tuple(sorted(s.key for s in specs)))
        if key in self._memo:
            return self._memo[key]
        players = tuple(sorted(s.player.id for s in specs))
        replayer = self.reference.replayer
        assert replayer is not None
        evidence = self._evidence_for(specs)
        proposal = replayer.rerun(self.trace, evidence)
        if any(s.agent for s in specs):
            reference = self.reference.reference_proposal(self.trace, evidence)
            if reference is not None:
                proposal = reference
            else:
                proposal = self._policy_faithful(
                    proposal, self.runner.run(Change(proposal=proposal, evidence=evidence))
                )
        ctx = self.runner.run(Change(proposal=proposal, evidence=evidence))
        assert ctx.verdict is not None
        correct = self.judge(proposal)
        out = Coalition(
            players=players,
            proposed_decision=proposal.proposed_decision,
            verdict=ctx.verdict.code,
            proposal_correct=correct,
            value=float(correct is False),
        )
        self._memo[key] = out
        return out

    def game(
        self, concern: Concern, specs: list[Spec], value: Callable[[list[Spec]], Coalition]
    ) -> AttributionGame:
        coalitions = [
            value(list(combo)) for k in range(len(specs) + 1) for combo in combinations(specs, k)
        ]
        return AttributionGame(
            concern=concern, players=tuple(s.player for s in specs), coalitions=tuple(coalitions)
        )

    # ------------------------------------------------------------------ the record

    def attribution(self, regret: float) -> ErrorAttribution:
        t = self.trace
        correct = self.record.proposal_correct
        assert correct is not None
        evidence_specs = self.evidence_specs() + self.missing_specs()
        verdict_game = None
        variant_used: VariantBacktest | None = None
        model_version: str | None = None
        t_raw: float | None = None
        if regret > 0:
            specs = list(evidence_specs)
            policy = self.policy_spec(specs)
            if policy is not None:
                specs.append(policy[0])
                variant_used = policy[1]
            threshold, model_version, t_raw = self.threshold_spec(specs)
            if threshold is not None:
                specs.append(threshold)
            agent = self.agent_spec(specs, Concern.VERDICT)
            if agent is not None:
                specs.append(agent)
            verdict_game = self.game(Concern.VERDICT, self._capped(specs), self.verdict_value)
        else:
            _, model_version, t_raw = self.threshold_spec([])
        causes = causes_from_game(verdict_game) if verdict_game is not None else []

        proposal_game = None
        method: ProposalMethod | None = None
        if not correct:
            proposal_game = self._proposal_game(evidence_specs)
            if proposal_game is not None:
                method = ProposalMethod.AGENT_REPLAY
                causes += causes_from_game(proposal_game)
            else:
                method = ProposalMethod.TRACE_RULES
                causes += self._trace_rules(evidence_specs)

        proposal_c = correctness(t.proposal.proposed_decision, correct)
        verdict_causes = rank(c for c in causes if c.concern is Concern.VERDICT)
        proposal_causes = rank(c for c in causes if c.concern is Concern.PROPOSAL)
        primary_from = verdict_causes if regret > 0 else proposal_causes
        kind = t.proposal.task.kind
        history = len(
            [h for h in self.batch.history.get(kind, []) if h.trace.trace_id != t.trace_id]
        )
        return ErrorAttribution(
            # the judged history only grows (outcomes are append-only), so its size tells
            # an attribution made later, on more outcomes, from a repeat of this one
            id=make_id(
                IdPrefix.ATTRIBUTION,
                t.trace_id,
                self.reference.mode.value,
                METHOD_VERSION,
                self.settings.version,
                str(history),
            ),
            trace_id=t.trace_id,
            outcome_id=self.outcome.id,
            proposal_correctness=proposal_c,
            verdict_correctness=verdict_correctness(t.verdict.code, proposal_c),
            reference_mode=self.reference.mode,
            costs=self.costs,
            regret=regret,
            verdict_game=verdict_game,
            proposal_game=proposal_game,
            proposal_method=method,
            causes=tuple(verdict_causes + proposal_causes),
            primary=primary_from[0].category if primary_from else None,
            policy_variant=variant_used,
            calibration_model=model_version if t_raw is not None else None,
            calibrated_threshold=t_raw,
            history_size=history,
            settings=self.settings.version,
            method=METHOD,
            method_version=METHOD_VERSION,
            created_at=self.engine._clock(),
        )

    def _capped(self, specs: list[Spec]) -> list[Spec]:
        """At most ``MAX_PLAYERS``: missing-field players that change nothing go first."""
        if len(specs) <= MAX_PLAYERS:
            return specs
        null = [
            s
            for s in specs
            if s.player.category is ErrorCategory.MISSING_EVIDENCE
            and not self._matters(s, [o for o in specs if o is not s], self.verdict_value)
        ]
        kept = [s for s in specs if s not in null]
        if len(kept) > MAX_PLAYERS:
            raise AttributionError(
                f"{len(kept)} interventions matter; at most {MAX_PLAYERS} can be attributed"
            )
        return kept

    def _proposal_game(self, evidence_specs: list[Spec]) -> AttributionGame | None:
        """The proposal game, if the agent can be re-run faithfully."""
        replayer = self.reference.replayer
        if replayer is None:
            return None
        again = replayer.rerun(self.trace, self.trace.evidence)
        if again.proposed_decision is not self.trace.proposal.proposed_decision:
            return None  # the hook does not reproduce the agent: read the trace instead
        specs = list(evidence_specs)
        agent = self.agent_spec(specs, Concern.PROPOSAL)
        if agent is not None:
            specs.append(agent)
        specs = specs[:MAX_PLAYERS]
        return self.game(Concern.PROPOSAL, specs, self.proposal_value)

    def _trace_rules(self, evidence_specs: list[Spec]) -> list[AttributedCause]:
        """Proposal causes read from the trace, without re-running the agent."""
        t = self.trace
        p = Concern.PROPOSAL
        # Against the policy on the evidence the agent was given: no correction of the
        # facts excuses it. (A rule that only fails once the facts are corrected is the
        # evidence's fault, handled below.)
        denies = [b for b in t.verdict.blockers if b.code is BlockerCode.POLICY_DENY]
        agent = f"{t.proposal.agent_id}@{t.proposal.agent_version}"
        if denies:
            rules = ", ".join(sorted({b.subject or "?" for b in denies}))
            return [
                AttributedCause(
                    concern=p,
                    category=ErrorCategory.AGENT_REASONING_ERROR,
                    detail=CauseDetail.DECISION_AGAINST_POLICY,
                    node_id=t.proposal.id,
                    subject=agent,
                    weight=1.0,
                    explanation=(
                        f"On the evidence it was given, the proposal violates hard rule(s) "
                        f"({rules}): {agent} decided against the policy."
                    ),
                )
            ]
        claims = {c.id: c for c in t.proposal.claims}
        misreported = []
        for v in t.verifications:
            claim = claims.get(v.claim_id)
            if v.status is not VerificationStatus.CONTRADICTED or claim is None:
                continue
            true = self.facts.get(claim.field)
            if true is None or not _agree(self.pack, claim.field, claim.value, true):
                misreported.append(claim)
        if misreported:
            return [
                AttributedCause(
                    concern=p,
                    category=ErrorCategory.AGENT_REASONING_ERROR,
                    detail=CauseDetail.MISREPORTED_EVIDENCE,
                    node_id=c.id,
                    subject=agent,
                    field=c.field,
                    weight=w,
                    explanation=f"{agent} claimed {c.field} = {c.value!r}, which its own "
                    "evidence contradicts.",
                )
                for c, w in zip(misreported, _split(len(misreported)), strict=True)
            ]
        source_of = {e.id: e.provenance.source_id for e in t.evidence}
        cited = {source_of[e] for c in t.proposal.claims for e in c.evidence_ids if e in source_of}
        relevant = [
            s
            for s in evidence_specs
            if s.player.category is ErrorCategory.MISSING_EVIDENCE or s.player.subject in cited
        ]
        if relevant:
            return [
                AttributedCause(
                    concern=p,
                    category=s.player.category,
                    detail=s.player.detail,
                    node_id=s.player.node_id,
                    source_type=s.player.source_type,
                    field=s.player.field,
                    subject=s.player.subject,
                    weight=w,
                    explanation=s.player.description,
                )
                for s, w in zip(relevant, _split(len(relevant)), strict=True)
            ]
        return [
            AttributedCause(
                concern=p,
                category=ErrorCategory.IRREDUCIBLE_NOISE,
                detail=CauseDetail.RESIDUAL,
                weight=1.0,
                explanation=(
                    "The facts the outcome revealed back the proposal's evidence, and the "
                    "proposal breaks no hard rule on them: no avoidable cause was found."
                ),
            )
        ]
