"""Phase 9 demo: three agents in three domains, audited by one pipeline.

    uv run python -m demos.phase9_domains                        # 300 cases per domain
    uv run python -m demos.phase9_domains --report docs/reports  # also writes the report

Three simulated worlds with hidden ground truth (``simulator/refund_world.py``,
``code_review_world.py``, ``support_qa_world.py``) feed three agents:

- a **refund-approval** assistant (``refund_request``);
- an AI **code reviewer** that approves or holds back pull requests
  (``code_change_review``);
- a retrieval-augmented **support answerer** (``support_answer``).

Each domain plugs in only through ``plugins/``: an evidence adapter, a verification
pack, a policy pack, source priors, an outcome adapter and attribution settings. One
``AuditPipeline`` is built once from the shipped plugin directories and audits all
three streams, interleaved on one simulated clock. Each domain is its own deployment
(audit database, hash-chained log, learning loop), because reliability and calibration
are learned per deployment.

Outcomes are **delayed** and arrive out of order: refunds are settled 30 to 90 days
later, a bad change shows up within 1 to 14 days (a clean one is confirmed after 14 to
21), and 65% of support customers come back 1 to 30 days later (the rest never do).
Each domain has one source that degrades halfway through.

After the run, every judged audit that cost regret or carried a wrong proposal is
attributed in ``simulator_truth`` and ``production`` mode. The pre-registered checks
(``mismatches``, fixed before the first full run) set the exit code.
"""

from __future__ import annotations

import argparse
import heapq
import inspect
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cli.catalog import pipeline_for
from core.attribution import (
    AttributionBatch,
    AttributionEngine,
    AttributionRegistry,
    AttributionStore,
    ProductionReference,
)
from core.attribution.engine import mandated
from core.contracts import Concern, ErrorCategory, VerdictCode
from core.contracts.calibration import ece
from core.engine import AuditPipeline, InMemoryEvidenceStore, default_pipeline
from core.evidence.reliability import SourceRegistry
from core.ledger import LogReport, verify_log
from core.policy.pack import PolicyRegistry
from core.replay import replay
from core.storage import Database
from core.verification.pack import PackRegistry
from demos.phase9.code_review import CodeReviewKit
from demos.phase9.common import PLUGINS, Deployment, DomainKit, SimReference
from demos.phase9.refund import RefundKit
from demos.phase9.support_qa import SupportKit
from simulator.code_review_world import CodeReviewWorld
from simulator.refund_world import RefundWorld
from simulator.support_qa_world import SupportWorld

START = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
#: Minutes between the three domains' cases on one day (they interleave on one clock).
STAGGER = 20
MODES = ("simulator_truth", "production")
EXECUTED = (VerdictCode.ALLOW, VerdictCode.ALLOW_WITH_WARNINGS)
REPLAY_EVERY = 25


def kits(degrade_at: int) -> list[DomainKit]:
    return [
        RefundKit(RefundWorld(degrade_at=degrade_at)),
        CodeReviewKit(CodeReviewWorld(degrade_at=degrade_at)),
        SupportKit(SupportWorld(degrade_at=degrade_at)),
    ]


def shared_pipeline(store: InMemoryEvidenceStore, clock: Any) -> AuditPipeline:
    """The one auditor: every shipped policy and verification pack, selected per task kind."""
    return default_pipeline(
        store,
        policies=PolicyRegistry.from_dir(PLUGINS / "policy_packs"),
        packs=PackRegistry.from_dir(PLUGINS / "verification_packs"),
        clock=clock,
    )


# ---------------------------------------------------------------------- the run


@dataclass
class Row:
    index: int
    case_id: str
    trace_id: str
    agent_version: str
    degraded: bool
    proposed: str
    verdict: VerdictCode
    mandated: bool
    raw: float
    audited_at: datetime
    pending: int  # this deployment's outcomes still outstanding when the case was audited
    correct: bool | None = None
    revealed_at: datetime | None = None
    calibrated: float | None = None  # prequential: the model fitted before the outcome

    @property
    def shown(self) -> float:
        return self.calibrated if self.calibrated is not None else self.raw


@dataclass
class DomainRun:
    kit: DomainKit
    dep: Deployment
    rows: list[Row] = field(default_factory=list)
    #: (outcome number, case index, posterior mean per source type) after each outcome.
    trajectory: list[tuple[int, int, dict[str, float]]] = field(default_factory=list)
    attributions: dict[str, AttributionBatch] = field(default_factory=dict)
    log: LogReport | None = None
    replays: dict[str, str] = field(default_factory=dict)
    versions: set[tuple[str, str, str | None]] = field(default_factory=set)

    @property
    def name(self) -> str:
        return self.kit.name

    def costs(self):  # type: ignore[no-untyped-def]
        return (
            AttributionRegistry.from_dir(PLUGINS / "attribution")
            .for_task(self.kit.task_kind)
            .regret
        )

    # ------------------------------------------------------------------ outcome metrics

    @property
    def judged(self) -> list[Row]:
        return [r for r in self.rows if r.correct is not None]

    def verdicts(self) -> Counter[str]:
        return Counter(r.verdict.value for r in self.rows)

    def regret(self) -> tuple[float, float]:
        """(with the auditor, if every judged proposal had executed unaudited)."""
        costs = self.costs()
        audited = sum(
            0.0 if (r.mandated and r.correct) else costs.regret(r.verdict, r.correct)
            for r in self.judged
        )
        unaudited = costs.wrong_action * sum(r.correct is False for r in self.judged)
        return round(audited, 4), round(unaudited, 4)

    def outcome_counts(self) -> dict[str, int]:
        j = self.judged
        return {
            "judged": len(j),
            "wrong_proposals": sum(r.correct is False for r in j),
            "wrong_executed": sum(r.correct is False and r.verdict in EXECUTED for r in j),
            "wrong_caught": sum(r.correct is False and r.verdict not in EXECUTED for r in j),
            "right_stopped": sum(
                r.correct is True and r.verdict not in EXECUTED and not r.mandated for r in j
            ),
        }

    def delays(self) -> dict[str, float]:
        revealed = [r for r in self.rows if r.revealed_at is not None]
        days = [(r.revealed_at - r.audited_at).total_seconds() / 86400 for r in revealed]  # type: ignore[operator]
        return {
            "revealed_share": round(len(revealed) / len(self.rows), 4) if self.rows else 0.0,
            "mean_delay_days": round(sum(days) / len(days), 2) if days else 0.0,
            "max_delay_days": round(max(days), 2) if days else 0.0,
            "mean_pending": round(sum(r.pending for r in self.rows) / len(self.rows), 2)
            if self.rows
            else 0.0,
        }

    def calibration_error(self) -> tuple[float, float]:
        """ECE of the raw score and of what a user is shown, over judged audits."""
        j = self.judged
        if not j:
            return 0.0, 0.0
        labels = [bool(r.correct) for r in j]
        return round(ece([r.raw for r in j], labels), 4), round(
            ece([r.shown for r in j], labels), 4
        )

    # ------------------------------------------------------------------ learning

    def learned_types(self) -> list[str]:
        return sorted({t for _, _, rel in self.trajectory for t in rel})

    def reliability_shift(self) -> tuple[dict[str, float], dict[str, float]] | None:
        """Reliability per learned source type just before the first outcome of a degraded
        case arrived, and at the end. None if no degraded case was ever revealed."""
        first = next(
            (k for k, (_, idx, _) in enumerate(self.trajectory) if idx >= self.kit.degrade_at),
            None,
        )
        if first is None:
            return None
        before = self.trajectory[first - 1][2] if first > 0 else self._priors()
        return before, self.trajectory[-1][2]

    def _priors(self) -> dict[str, float]:
        reg = SourceRegistry.from_yaml(PLUGINS / "source_priors" / self.kit.priors_file)
        return {p.source_type: round(p.prior.mean, 6) for p in reg.priors}

    # ------------------------------------------------------------------ attribution

    def causes(self, mode: str) -> Counter[str]:
        batch = self.attributions.get(mode)
        if batch is None:
            return Counter()
        return Counter(a.primary.value if a.primary else "none" for a in batch.attributions)

    def bad_evidence_by_source(self, mode: str) -> dict[str, float]:
        """Verdict regret attributed to BAD_EVIDENCE, by source type."""
        batch = self.attributions.get(mode)
        out: Counter[str] = Counter()
        if batch is None:
            return {}
        for a in batch.attributions:
            for c in a.of(Concern.VERDICT):
                if c.category is ErrorCategory.BAD_EVIDENCE:
                    out[c.source_type or "?"] += a.regret * c.weight
        return {k: round(v, 4) for k, v in sorted(out.items())}


@dataclass
class Phase9Run:
    domains: list[DomainRun]
    n: int
    degrade_at: int
    auditor: str
    shared_stages: bool

    def close(self) -> None:
        for d in self.domains:
            d.dep.db.close()

    def __enter__(self) -> Phase9Run:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def domain(self, name: str) -> DomainRun:
        return next(d for d in self.domains if d.name == name)


def _reliability(dr: DomainRun) -> dict[str, float]:
    reg = dr.dep.loop.registry()
    return {t: round(reg.prior(t).prior.mean, 6) for t in dr.dep.loop.states()}


def run(
    n: int = 300,
    *,
    degrade_at: int | None = None,
    attribute: bool = True,
    replay_every: int = REPLAY_EVERY,
    db_dir: Path | None = None,
) -> Phase9Run:
    """``db_dir`` keeps each deployment's audit database there (``<domain>.db``), for
    ``python -m cli verify / replay / attribute``; by default they are in memory."""
    degrade_at = n // 2 if degrade_at is None else degrade_at
    clock = {"t": START}
    now = lambda: clock["t"]  # noqa: E731
    store = InMemoryEvidenceStore()
    base = shared_pipeline(store, now)
    runs = []
    for kit in kits(degrade_at):
        db = None
        if db_dir is not None:
            db_dir.mkdir(parents=True, exist_ok=True)
            db = Database.at(str(db_dir / f"{kit.name}.db"))
        runs.append(DomainRun(kit, Deployment.open(kit, base, store, now, db)))
    pending: list[tuple[datetime, int, int, str]] = []  # (due, seq, domain, case ID)
    outstanding = [0] * len(runs)
    by_case: list[dict[str, Row]] = [{} for _ in runs]
    seq = 0

    def deliver(until: datetime | None) -> None:
        while pending and (until is None or pending[0][0] <= until):
            due, _, k, case_id = heapq.heappop(pending)
            clock["t"] = due
            dr = runs[k]
            result = dr.dep.reveal(case_id, due)
            outstanding[k] -= 1
            row = by_case[k][case_id]
            row.correct = result.record.proposal_correct
            row.revealed_at = due
            row.calibrated = result.record.calibrated_confidence
            dr.trajectory.append((len(dr.trajectory) + 1, row.index, _reliability(dr)))

    for day in range(n):
        for k, dr in enumerate(runs):
            when = START + timedelta(days=day, minutes=STAGGER * k)
            deliver(when)
            clock["t"] = when
            case = dr.kit.case(day)
            trace = dr.dep.audit(case, when)
            v = trace.component_versions
            dr.versions.add((v.auditor, v.policy_pack, v.verification_pack))
            row = Row(
                index=day,
                case_id=case.case_id,
                trace_id=trace.trace_id,
                agent_version=trace.proposal.agent_version,
                degraded=day >= degrade_at,
                proposed=trace.proposal.proposed_decision.value,
                verdict=trace.verdict.code,
                mandated=mandated(trace),
                raw=trace.verdict.confidence.overall,
                audited_at=when,
                pending=outstanding[k],
            )
            dr.rows.append(row)
            by_case[k][case.case_id] = row
            if case.reveal_after is not None:
                seq += 1
                heapq.heappush(pending, (when + case.reveal_after, seq, k, case.case_id))
                outstanding[k] += 1
    deliver(None)  # the world keeps turning until every outcome is in

    shared = all(dr.dep.pipeline.stages is base.stages for dr in runs) and all(
        p.stages is base.stages for dr in runs for p in dr.dep.pipelines.values()
    )
    for dr in runs:
        dr.log = verify_log(dr.dep.db)
        sample = dr.rows[::replay_every] + dr.rows[-1:]
        for row in sample:
            trace = dr.dep.repo.load_trace(row.trace_id)
            report = replay(trace, lambda s, tr=trace, db=dr.dep.db: pipeline_for(tr, s, db))
            dr.replays[row.case_id] = report.status.value
        if attribute:
            settings = AttributionRegistry.from_dir(PLUGINS / "attribution")
            judged = [row.trace_id for row in dr.judged]  # agent escalations are not judged
            for mode in MODES:
                dr.attributions[mode] = engine_for(dr, mode, settings, now).run(judged)
    return Phase9Run(runs, n, degrade_at, base.component_versions.auditor, shared)


def engine_for(
    dr: DomainRun, mode: str, settings: AttributionRegistry, clock: Any
) -> AttributionEngine:
    reference = SimReference(dr.dep) if mode == "simulator_truth" else ProductionReference()
    return AttributionEngine(
        dr.dep.loop,
        dr.dep.pipeline_for,
        settings=settings,
        reference=reference,
        store=AttributionStore(dr.dep.repo),
        clock=clock,
    )


# ---------------------------------------------------------------------- acceptance


def _expected_packs(dr: DomainRun) -> tuple[str, str | None]:
    policy = PolicyRegistry.from_dir(PLUGINS / "policy_packs").for_task(dr.kit.task_kind)
    pack = PackRegistry.from_dir(PLUGINS / "verification_packs").for_task(dr.kit.task_kind)
    assert policy is not None and pack is not None
    return policy.version, pack.version


def mismatches(r: Phase9Run) -> list[str]:
    """The pre-registered acceptance checks that fail (see docs/PHASE9_DECISIONS.md)."""
    out: list[str] = []
    # 1. one pipeline
    if not r.shared_stages:
        out.append("a deployment audited with stages other than the shared pipeline's")
    for d in r.domains:
        policy, pack = _expected_packs(d)
        if d.versions != {(r.auditor, policy, pack)}:
            out.append(f"{d.name}: traces name {sorted(d.versions, key=str)}")
    for d in r.domains:
        # 2. every verdict
        missing = {v.value for v in VerdictCode} - set(d.verdicts())
        if missing:
            out.append(f"{d.name}: verdicts never reached: {sorted(missing)}")
        # 3. value
        audited, unaudited = d.regret()
        if not audited < unaudited:
            out.append(f"{d.name}: regret with the auditor {audited} >= without {unaudited}")
        # 4. learning under delay
        shift = d.reliability_shift()
        if shift is None:
            out.append(f"{d.name}: no outcome of a degraded case arrived")
        else:
            before, after = shift
            t = d.kit.degrading
            drop = before.get(t, 0.0) - after.get(t, 0.0)
            if drop < 0.1:
                out.append(f"{d.name}: {t} reliability fell only {drop:.3f}")
            for other in sorted(set(after) - {t}):
                moved = abs(after[other] - before.get(other, after[other]))
                if moved >= drop / 2:
                    out.append(f"{d.name}: {other} moved {moved:.3f} ({t} fell {drop:.3f})")
        # 5. integrity
        if d.log is None or not d.log.ok:
            out.append(f"{d.name}: audit log does not verify")
        bad = {k: v for k, v in d.replays.items() if v != "identical"}
        if bad or not d.replays:
            out.append(f"{d.name}: replays not identical: {bad or 'none run'}")
        # 6. attribution
        for mode in MODES:
            batch = d.attributions.get(mode)
            if batch is None:
                out.append(f"{d.name}: no {mode} attribution run")
            elif batch.skipped:
                out.append(f"{d.name}: {mode} skipped {len(batch.skipped)}: {batch.skipped[0]}")
    return out


# ---------------------------------------------------------------------- printing


def summary(r: Phase9Run) -> str:
    lines = [
        f"{r.n} cases per domain, sources degrade at case {r.degrade_at}; "
        f"auditor {r.auditor} (one pipeline: {r.shared_stages})",
        "",
    ]
    for d in r.domains:
        audited, unaudited = d.regret()
        c = d.outcome_counts()
        dl = d.delays()
        raw_ece, shown_ece = d.calibration_error()
        lines += [
            f"[{d.name}] task {d.kit.task_kind}",
            "  verdicts: " + ", ".join(f"{k} {v}" for k, v in sorted(d.verdicts().items())),
            f"  judged {c['judged']}: wrong proposals {c['wrong_proposals']} "
            f"(caught {c['wrong_caught']}, executed {c['wrong_executed']}), "
            f"right ones stopped {c['right_stopped']}",
            f"  regret with the auditor {audited} vs unaudited {unaudited}",
            f"  outcomes: {dl['revealed_share']:.0%} revealed, mean delay "
            f"{dl['mean_delay_days']} days (max {dl['max_delay_days']}), "
            f"{dl['mean_pending']} pending per audit",
            f"  ECE raw {raw_ece}, shown {shown_ece}",
        ]
        shift = d.reliability_shift()
        if shift is not None:
            before, after = shift
            lines.append(
                "  reliability (first degraded outcome -> end): "
                + ", ".join(
                    f"{t} {before.get(t, after[t]):.3f}->{after[t]:.3f}" for t in sorted(after)
                )
            )
        for mode in MODES:
            if mode in d.attributions:
                causes = d.causes(mode)
                lines.append(
                    f"  {mode}: {len(d.attributions[mode].attributions)} attributed, "
                    + ", ".join(f"{k} {v}" for k, v in causes.most_common())
                )
        replays = dict(Counter(d.replays.values()))
        lines.append(f"  log ok: {d.log.ok if d.log else None}; replays: {replays}")
        lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=inspect.cleandoc(__doc__ or "").splitlines()[0])
    ap.add_argument("--cases", type=int, default=300, help="cases per domain")
    ap.add_argument("--degrade-at", type=int, default=None)
    ap.add_argument("--no-attribution", action="store_true")
    ap.add_argument("--report", type=Path, default=None, help="write the report here")
    ap.add_argument(
        "--db-dir", type=Path, default=None, help="keep each domain's audit database here"
    )
    args = ap.parse_args(argv)
    with run(
        args.cases,
        degrade_at=args.degrade_at,
        attribute=not args.no_attribution,
        db_dir=args.db_dir,
    ) as r:
        print(summary(r))
        problems = mismatches(r)
        for p in problems:
            print("MISMATCH:", p)
        if not problems:
            print("All pre-registered checks pass.")
        if args.report is not None:
            from demos.phase9_report import write_report

            for path in write_report(r, args.report):
                print("wrote", path)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
