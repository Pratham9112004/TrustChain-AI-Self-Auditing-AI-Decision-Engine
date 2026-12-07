"""Phase 8 demo: error attribution on planted causes, and aggregated over a run.

    uv run python -m demos.phase8_attribution                        # full run, prints a summary
    uv run python -m demos.phase8_attribution --report docs/reports  # also writes the report

Two simulated deployments (``simulator/planted_loans.py``) run the real auditor and the
real learning loop:

- the **standard world**: warm-up cases (ordinary source errors; a stale credit-bureau
  feed from the middle of the warm-up; a risk cliff just under the 43% DTI limit), then
  planted cases of six causes;
- the **hidden-risk world**: approvals default far more often than any evidence shows;
  after a warm-up the calibrator knows it, then MISCALIBRATION cases are planted.

Every planted case goes wrong for one known reason. The attribution engine never sees
the label. Planted cases are **probes**: all of them are audited with what the warm-up
taught, and only then are their outcomes revealed. (Played one by one, a run of cases
that are *all* errors by construction would teach the loop that errors are the norm,
and the later probes would be audited by a deployment no real stream produces.)

Each planted audit is attributed three times, from the same stored audits and outcomes:

- ``simulator_truth``: all true facts, expected-regret backtests, the agent replay hook
  and a reference agent (``SimReference``);
- ``production``: the facts the outcome revealed, realized-regret backtests, no agent
  hook (the agent is a REST client);
- ``production_partial``: as production, but the outcome reveals only income, debt and
  score (not the prior default), as a lender often learns.

Acceptance (fixed before the first run, ``mismatches``): in ``simulator_truth`` mode
the top cause matches the planted cause for at least 90% of planted audits, and for at
least 80% of each cause's audits. The production modes are measured and reported, with
no bar: they show what the approximation loses.

The standard world's attributions are then aggregated by cause and source with
recommendations (production mode, as a deployment would see it).
"""

from __future__ import annotations

import argparse
import csv
import io
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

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
    OutcomeReport,
    ReferenceMode,
    Task,
)
from core.contracts.common import ScalarValue
from core.engine import AuditPipeline, InMemoryEvidenceStore, default_pipeline
from core.evidence import Extraction
from core.evidence.reliability import SourceRegistry
from core.feedback import LearningLoop
from core.graph import GraphRepository
from core.ledger import LogReport, verify_log
from core.policy.pack import PolicyRegistry
from core.storage import Database
from core.verification.pack import PackRegistry
from demos.loan_agents import BUGGY, CORRECT, LoanAgents, Underwriter
from plugins.adapters import ApiResponseAdapter, DbRowAdapter, TextDocumentAdapter
from plugins.outcomes import default_outcome_adapters
from simulator.planted_loans import Plant, PlantedCase, PlantedLoanWorld

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"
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
#: What a lender typically learns after the fact (no bureau flags).
PARTIAL_FACTS = (
    "applicant.monthly_income",
    "applicant.annual_income",
    "applicant.monthly_debt",
    "bureau.credit_score",
)
ACCURACY_BAR = 0.9
RECALL_BAR = 0.8
#: Log-odds added to default risk for DTI in the cliff band (standard world).
CLIFF_Z = 3.0
#: Log-odds of default risk no source reports (hidden-risk world). At 3.5 approvals were
#: still right ~60% of the time: the calibrated probability stayed above the 0.5 gate and
#: the errors were, correctly, noise. 5.0 puts it below the gate.
HIDDEN_RISK_Z = 5.0

PAYSTUB = """\
Northwind Traders - Payroll
Employee: {name}
Employer: Northwind Traders
Employment start: 2021-03-01
Gross pay (monthly): {income:,.2f} USD
"""


# ---------------------------------------------------------------------- the world -> audits


def case_file(case: PlantedCase, store: InMemoryEvidenceStore, when: datetime) -> list[Extraction]:
    """Ingest what the sources report."""
    r, name = case.reports, f"Applicant {case.case_id}"
    text = TextDocumentAdapter()
    pay = text.extract(
        text.record(
            PAYSTUB.format(name=name, income=r.paystub_income),
            source_type="paystub",
            case_id=case.case_id,
            received_at=when,
        ),
        extracted_at=when,
    )
    db = DbRowAdapter("loan_applications", ["application_id"])
    app = db.extract(
        db.record(
            {
                "application_id": case.case_id,
                "applicant_name": name,
                "employer": "Northwind Traders",
                "currency": "USD",
                "annual_income": round(r.app_annual_income, 2),
                "loan_amount": case.truth.loan_amount,
                "monthly_debt": r.app_monthly_debt,
                "purpose": "Car",
            },
            case_id=case.case_id,
            received_at=when,
        ),
        extracted_at=when,
    )
    body: dict[str, object] = {
        "score": r.bureau_score,
        "monthly_obligations": r.bureau_debt,
        "bankruptcy": False,
        "open_collections": 0,
    }
    if r.bureau_has_default is not None:
        body["has_default"] = r.bureau_has_default
    api = ApiResponseAdapter("api.credit_bureau")
    bureau = api.extract(
        api.record(
            method="GET",
            url=f"https://bureau.example.com/v2/soft-pull/{case.case_id}",
            status=200,
            body=body,
            case_id=case.case_id,
            received_at=when,
        ),
        extracted_at=when,
    )
    for x in (pay, app, bureau):
        store.ingest(x)
    return [pay, app, bureau]


def propose(
    case: PlantedCase, extractions: Sequence[Extraction], when: datetime
) -> DecisionProposal:
    agent: Underwriter = BUGGY if case.buggy_agent else CORRECT
    sources = [x.source for x in extractions]
    evidence = [e for x in extractions for e in x.evidence]
    task = Task(kind="loan_underwriting", case_id=case.case_id)
    return agent.propose(task, sources, evidence, when)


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
        registry = self.loop.registry()
        if self.pipeline.component_versions.source_priors != registry.version:
            self.pipeline = self.pipeline.with_reliability(registry)
        self.pipelines.setdefault(registry.version, self.pipeline)
        extractions = case_file(case, self.store, when)
        result = self.pipeline.audit(propose(case, extractions, when))
        self.repo.save(result.trace)
        self.cases[case.case_id] = case
        self.traces[case.case_id] = result.trace_id
        self.audited_at[case.case_id] = when
        return result.trace_id

    def reveal(self, case: PlantedCase) -> None:
        """Record the case's outcome a year after its audit (the loop learns from it)."""
        self.clock["t"] = self.audited_at[case.case_id] + timedelta(days=365)
        self.loop.record(
            OutcomeReport(
                trace_id=self.traces[case.case_id],
                adapter="loan_repayment",
                payload={"defaulted": case.defaulted, "revealed_facts": case.revealed_facts()},
                observed_at=self.clock["t"],
                reported_by="simulator",
            )
        )

    def pipeline_for(self, trace: AuditTrace) -> AuditPipeline:
        return self.pipelines[trace.component_versions.source_priors or ""]


def make_world(name: str, db: Database) -> World:
    clock = {"t": START}
    repo = GraphRepository(db, clock=lambda: clock["t"])
    base = SourceRegistry.from_yaml(PLUGINS / "source_priors" / "loan.yaml")
    packs = PackRegistry.from_dir(PLUGINS / "verification_packs")
    loop = LearningLoop(
        repo, base, default_outcome_adapters(), packs=packs, clock=lambda: clock["t"]
    )
    store = InMemoryEvidenceStore()
    pipeline = default_pipeline(
        store,
        policies=PolicyRegistry.from_dir(PLUGINS / "policy_packs"),
        packs=packs,
        reliability=base,
        clock=lambda: clock["t"],
    )
    return World(name, db, repo, loop, store, pipeline, clock)


# ---------------------------------------------------------------------- references


@dataclass(frozen=True)
class SimReference:
    """Simulator truth: every true fact, the true risk, the agent hook and a reference agent."""

    cases: Mapping[str, PlantedCase]
    agents: LoanAgents
    mode: ReferenceMode = ReferenceMode.SIMULATOR_TRUTH

    @property
    def replayer(self) -> LoanAgents:
        return self.agents

    def facts(self, trace: AuditTrace, outcome: Outcome) -> Mapping[str, ScalarValue]:
        return self.cases[trace.case_id].revealed_facts()

    def p_correct(self, trace: AuditTrace, decision: Decision) -> float | None:
        p = self.cases[trace.case_id].p_default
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
        "simulator_truth": lambda: SimReference(world.cases, LoanAgents()),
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
class Phase8Run:
    planted: list[Planted]
    standard: World
    hidden: World
    aggregate: AttributionReport
    aggregate_attributions: list[ErrorAttribution]
    logs: dict[str, LogReport]
    skipped: dict[str, list[str]]
    warmup: int
    degrade_at: int | None
    aggregate_all: bool = True

    def close(self) -> None:
        """Close both worlds' databases (the run's results stay readable)."""
        for w in (self.standard, self.hidden):
            w.db.close()

    def __enter__(self) -> Phase8Run:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def confusion(self, mode: str) -> dict[Plant, Counter[str]]:
        out: dict[Plant, Counter[str]] = defaultdict(Counter)
        for p in self.planted:
            got = p.found.get(mode)
            out[p.plant][got.value if got is not None else "none"] += 1
        return out

    def accuracy(self, mode: str) -> float:
        hits = sum(p.found.get(mode) is not None and p.found[mode].value == p.plant.value
                   for p in self.planted)  # fmt: skip
        return hits / len(self.planted)

    def recall(self, mode: str) -> dict[Plant, float]:
        out: dict[Plant, float] = {}
        for plant, row in sorted(self.confusion(mode).items()):
            out[plant] = row[plant.value] / sum(row.values())
        return out


def run(
    *,
    warmup: int = 240,
    per_cause: int = 20,
    hidden_warmup: int = 160,
    degrade_at: int | None = 120,
    settings: AttributionRegistry | None = None,
    aggregate_all: bool = True,
) -> Phase8Run:
    """The planted-cause run. ``aggregate_all=False`` aggregates only the planted audits
    (the full aggregate re-attributes every audit of the standard world: most of the cost).
    """
    settings = settings or AttributionRegistry.from_dir(PLUGINS / "attribution")
    standard = make_world("standard", Database())
    world = PlantedLoanWorld(cliff_z=CLIFF_Z, degrade_at=degrade_at)
    for i in range(warmup):
        standard.play(world.warmup(i))
    planted: list[Planted] = []
    probes = [world.planted(plant, k) for k in range(per_cause) for plant in STANDARD_CAUSES]
    for case in probes:
        planted.append(Planted(case.case_id, "standard", case.plant, standard.audit(case)))
    for case in probes:
        standard.reveal(case)

    hidden = make_world("hidden_risk", Database())
    hidden_world = PlantedLoanWorld(
        seed=9,
        hidden_risk_z=HIDDEN_RISK_Z,
        dti_range=(0.10, 0.36),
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

    # the aggregate view: every audit of the standard world, as a deployment sees it
    if aggregate_all:
        batch = engine_for(standard, "production", settings).run()
    agents = {
        tid: f"{t.proposal.agent_id}@{t.proposal.agent_version}"
        for tid, t in (
            (a.trace_id, standard.repo.load_trace(a.trace_id)) for a in batch.attributions
        )
    }
    reliability = {t: s.mean for t, s in standard.loop.states().items()}
    aggregate = build_report(
        batch.attributions,
        agents=agents,
        reliability=reliability,
        settings=settings.for_task("loan_underwriting").recommendations,
    )
    return Phase8Run(
        planted=planted,
        standard=standard,
        hidden=hidden,
        aggregate=aggregate,
        aggregate_attributions=batch.attributions,
        logs={w.name: verify_log(w.db) for w in (standard, hidden)},
        skipped=dict(skipped),
        warmup=warmup,
        degrade_at=degrade_at,
        aggregate_all=aggregate_all,
    )


def mismatches(r: Phase8Run) -> list[str]:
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


# ---------------------------------------------------------------------- output


def confusion_md(r: Phase8Run, mode: str) -> list[str]:
    cols = [c.value for c in ErrorCategory] + ["none"]
    short = {c: c.replace("_", " ") for c in cols}
    lines = [
        "| planted \\ found | " + " | ".join(short[c] for c in cols) + " | recall |",
        "|---|" + "---:|" * (len(cols) + 1),
    ]
    rec = r.recall(mode)
    for plant, row in sorted(r.confusion(mode).items(), key=lambda x: list(Plant).index(x[0])):
        cells = [str(row.get(c, 0) or "") for c in cols]
        lines.append(f"| {short[plant.value]} | " + " | ".join(cells) + f" | {rec[plant]:.2f} |")
    return lines


def planted_csv(r: Phase8Run) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["case_id", "world", "planted", "trace_id", *MODES])
    for p in r.planted:
        w.writerow(
            [p.case_id, p.world, p.plant.value, p.trace_id]
            + [(p.found.get(m).value if p.found.get(m) else "none") for m in MODES]  # type: ignore[union-attr]
        )
    return buf.getvalue()


def report_md(r: Phase8Run) -> str:
    n = len(r.planted)
    per = Counter(p.plant for p in r.planted)
    agg = r.aggregate
    lines = [
        "# Phase 8: error attribution (planted causes and aggregate)",
        "",
        "Generated by `uv run python -m demos.phase8_attribution --report docs/reports`; "
        "regenerated and compared by `pytest -m slow`, so the numbers cannot be edited by hand.",
        "",
        "## What was run",
        "",
        f"- **Standard world** (`simulator/planted_loans.py`, seed 8): {r.warmup} warm-up cases "
        f"(ordinary source errors; the credit bureau's feed goes stale at case {r.degrade_at}; "
        f"true default risk jumps by {CLIFF_Z:g} log-odds for DTI in (0.387, 0.43]), then "
        "planted cases of six causes.",
        f"- **Hidden-risk world** (seed 9): {HIDDEN_RISK_Z:g} log-odds of default risk that no "
        "source reports, so most approvals default; after the warm-up the calibrator has "
        "learned it, then MISCALIBRATION cases are planted. (At 3.5 log-odds approvals were "
        "still right about 60% of the time, the calibrated probability stayed above the 0.5 "
        "gate, and the same errors were, correctly, attributed to noise.)",
        f"- {n} planted audits ({', '.join(f'{per[c]} {c.value}' for c in Plant if per[c])}). "
        "Every one went wrong for its planted reason; the attribution never sees the label.",
        "- Planted cases are **probes**: all are audited with what the warm-up taught, then "
        "their outcomes are revealed. (A stream of cases that are all errors by construction "
        "would otherwise teach the learning loop that errors are the norm.)",
        "- Every audit ran through the real pipeline (loan packs) and the real learning loop "
        "(reliability, calibration), and was stored in a hash-chained audit log.",
        "",
        "## Simulator truth vs production",
        "",
        "Simulator worlds give **ground truth**: every true fact, the true probability that a "
        "decision is right, and a reference (bug-free) agent. In `simulator_truth` mode the "
        "attribution uses all of it: facts for the counterfactual evidence, *expected* regret "
        "for policy backtests (no outcome noise), the agent replay hook and the reference agent.",
        "",
        "**Production approximation.** A deployment has none of that. In `production` mode the "
        "attribution uses only the facts the outcome revealed, scores policy variants on "
        "*realized* regret with a significance test, and cannot re-run the agent (a REST "
        "client): an agent's errors are read from the trace (a proposal that breaks a hard "
        "rule on the evidence it was given; a claim its own evidence contradicts). "
        "`production_partial` also hides the prior-default flag, as a lender often never "
        "learns it. Real lending adds selective labels (no outcome for denied applicants), "
        "which this simulator does not impose.",
        "",
    ]
    for mode in MODES:
        acc = r.accuracy(mode)
        lines += [
            f"### `{mode}`: top-cause accuracy {acc:.2f}",
            "",
            *confusion_md(r, mode),
            "",
        ]
    lines += [
        f"Acceptance (fixed before the first run): `simulator_truth` accuracy >= {ACCURACY_BAR} "
        f"and every cause's recall >= {RECALL_BAR}. "
        + ("**Passed.**" if not mismatches(r) else "**FAILED:** " + "; ".join(mismatches(r))),
        "",
        "What this does and does not show: each planted case has exactly one defect, chosen "
        "from the seven the engine was built to find, so a high score says the counterfactual "
        "machinery recovers a single clean defect. It is not an estimate of accuracy on real "
        "errors. `production` matches `simulator_truth` here because the simulated outcome "
        "reveals every fact the planted defects touch and the history is long enough for the "
        "realized-regret backtest; `production_partial` shows what is lost when the outcome "
        "does not reveal the fact (the omitted prior default becomes noise).",
        "",
        "## Aggregate: the standard world as a deployment sees it (`production`)",
        "",
        *(
            []
            if r.aggregate_all
            else ["Planted audits only (`aggregate_all=False`): a smoke view.", ""]
        ),
        f"{agg.attributions} judged audits cost regret or had a wrong proposal; total regret "
        f"{agg.total_regret:.2f} (an executed wrong decision costs 1, a needless block 0.5, a "
        "needless escalation 0.1; escalations the policy mandates are not errors).",
        "",
        "| cause | largest cause in | involved in | regret | share |",
        "|---|---:|---:|---:|---:|",
    ]
    lines += [
        f"| {c.category.value} | {c.primary} | {c.involved} | {c.regret:.2f} | {c.share:.0%} |"
        for c in agg.by_cause
    ]
    lines += ["", "| source type | cause | audits | regret | share |", "|---|---|---:|---:|---:|"]
    lines += [
        f"| {s.source_type} | {s.category.value} | {s.involved} | {s.regret:.2f} | {s.share:.0%} |"
        for s in agg.by_source
    ]
    lines += ["", "Agent-side causes of wrong proposals (caught or not):", ""]
    lines += [
        f"- {a.agent}: {a.wrong_proposals} wrong, {a.caught} caught; "
        + ", ".join(f"{k.value} {v:.1f}" for k, v in sorted(a.by_cause.items()))
        for a in agg.agents
    ]
    lines += ["", "### Recommendations (never applied automatically)", ""]
    lines += [
        f"{rec.rank}. **{rec.category.value}: {rec.subject}.** {rec.finding} *{rec.action}*"
        for rec in agg.recommendations
    ]
    lines += [
        "",
        "## Limits",
        "",
        "- The worlds, error processes and planted defects are invented; the run shows the "
        "machinery recovers causes it was designed to recover, not that real errors fall into "
        "these seven classes this cleanly.",
        "- Planted cases are drawn so that exactly one defect is present. Real errors often "
        "have several; the Shapley shares split them, and the top cause is then less meaningful.",
        "- A policy gap is only found among the generated one-rule variants (threshold moves, "
        "material guards, missing-effect and soft-rule hardening).",
        "- MISCALIBRATION needs an active calibration model at decision time (>= 30 judged "
        "outcomes, both classes); before that, the same errors are noise.",
        "",
        "Logs: "
        + "; ".join(
            f"{k} {'OK' if v.ok else 'FAILED'} ({v.entries} entries)" for k, v in r.logs.items()
        ),
        "",
    ]
    return "\n".join(lines)


def write_report(r: Phase8Run, directory: Path) -> None:
    out = directory / "phase8"
    out.mkdir(parents=True, exist_ok=True)
    (out / "planted.csv").write_text(planted_csv(r), encoding="utf-8", newline="\n")
    (directory / "phase8_attribution.md").write_text(report_md(r), encoding="utf-8", newline="\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", type=Path, help="directory to write the report into")
    parser.add_argument("--warmup", type=int, default=240, help="standard-world warm-up cases")
    parser.add_argument("--per-cause", type=int, default=20, help="planted cases per cause")
    parser.add_argument("--hidden-warmup", type=int, default=160, help="hidden-world warm-up")
    parser.add_argument(
        "--planted-only", action="store_true", help="aggregate only the planted audits (fast)"
    )
    args = parser.parse_args(argv)
    r = run(
        warmup=args.warmup,
        per_cause=args.per_cause,
        hidden_warmup=args.hidden_warmup,
        degrade_at=args.warmup // 2,
        aggregate_all=not args.planted_only,
    )
    r.close()  # everything below reads the computed results, not the databases
    for mode in MODES:
        print(f"{mode}: top-cause accuracy {r.accuracy(mode):.3f}")
        for plant, rec in r.recall(mode).items():
            print(f"  {plant.value:24s} recall {rec:.2f}")
    print(f"aggregate: {r.aggregate.attributions} attributions, regret {r.aggregate.total_regret}")
    for rec in r.aggregate.recommendations:
        print(f"  {rec.rank}. {rec.category.value}: {rec.subject}")
    if args.report:
        write_report(r, args.report)
        print(f"wrote {args.report / 'phase8_attribution.md'}")
    problems = mismatches(r)
    for p in problems:
        print("MISMATCH:", p)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
