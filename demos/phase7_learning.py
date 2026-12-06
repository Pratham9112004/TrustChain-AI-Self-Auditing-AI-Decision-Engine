"""Phase 7 demo: learning from outcomes over a longitudinal run.

    uv run python -m demos.phase7_learning                     # 800 cases, prints a summary
    uv run python -m demos.phase7_learning --report docs/reports   # also writes data + plots

A synthetic loan world (``simulator/loan_world.py``) with hidden ground truth produces
one case after another. For each case:

1. the case file (paystub, application row, credit-bureau response) is built from what
   the **sources report**, which may be wrong;
2. a simple mock underwriter proposes approve or deny from the paystub and the bureau;
3. the real auditor pipeline (loan verification and policy packs) audits it, weighing
   sources by the reliability **learned so far**, and the audit is stored and logged;
4. the world reveals the outcome (default or not, and the true applicant figures) through
   the ``loan_repayment`` outcome adapter; the learning loop updates source reliability
   and, every 10 judged outcomes, refits the calibrator.

At case ``degrade_at`` (400) the bureau's data feed goes stale. The run measures:

- **calibration error per block of 100 cases**: ECE of the raw score read as if it were a
  probability, and of the confidence a user would be shown (the calibrated probability
  once a model is active, else the raw score). Every calibrated value is a *prequential*
  forecast: made by the model fitted before that outcome arrived;
- **reliability trajectories**: each source type's posterior mean after every case.

Exit code 0 only if the pre-registered acceptance checks hold (``mismatches``):
calibration error ends below where it started and below the raw score's; the calibrator
went none -> Platt -> isotonic; the bureau's reliability falls by at least 0.1 after it
degrades while every other source moves less than half as much; the audit log verifies;
and audits made under learned reliability replay identically.

The driver is the only code that sees the ground truth: it plays the world. The auditor
sees it only through outcomes, after each decision.
"""

from __future__ import annotations

import argparse
import csv
import io
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cli.catalog import pipeline_for
from core.contracts import (
    Claim,
    DecisionProposal,
    OutcomeReport,
    Rationale,
    Task,
)
from core.contracts.calibration import CalibrationMethod, brier, ece, reliability_bins
from core.engine import InMemoryEvidenceStore, default_pipeline
from core.evidence import Extraction
from core.evidence.reliability import SourceRegistry
from core.feedback import LearningLoop
from core.graph import GraphRepository
from core.ledger import LogReport, verify_log
from core.policy.pack import PolicyRegistry
from core.replay import replay
from core.storage import Database
from core.verification.pack import PackRegistry
from plugins.adapters import ApiResponseAdapter, DbRowAdapter, TextDocumentAdapter
from plugins.outcomes import default_outcome_adapters
from simulator.loan_world import LoanWorld, SimCase

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"
START = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
SOURCE_TYPES = ("paystub", "db.loan_applications", "api.credit_bureau")
DEGRADING = "api.credit_bureau"
BLOCK = 100

PAYSTUB = """\
Northwind Traders - Payroll
Employee: {name}
Employer: Northwind Traders
Employment start: 2021-03-01
Gross pay (monthly): {income:,.2f} USD
"""


# ---------------------------------------------------------------------- the world -> case files


def case_file(case: SimCase, store: InMemoryEvidenceStore) -> DecisionProposal:
    """Ingest what the sources report, and the mock agent's proposal built from them."""
    when = START + timedelta(days=case.index)
    r, name = case.reports, f"Applicant {case.index}"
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
                "annual_income": r.app_annual_income,
                "loan_amount": case.truth.loan_amount,
                "monthly_debt": r.app_monthly_debt,
                "purpose": "Car",
            },
            case_id=case.case_id,
            received_at=when,
        ),
        extracted_at=when,
    )
    api = ApiResponseAdapter("api.credit_bureau")
    bureau = api.extract(
        api.record(
            method="GET",
            url=f"https://bureau.example.com/v2/soft-pull/{case.case_id}",
            status=200,
            body={
                "score": r.bureau_score,
                "monthly_obligations": r.bureau_debt,
                "has_default": False,
                "bankruptcy": False,
                "open_collections": 0,
            },
            case_id=case.case_id,
            received_at=when,
        ),
        extracted_at=when,
    )
    for x in (pay, app, bureau):
        store.ingest(x)
    return propose(case, pay, app, bureau, when)


def propose(
    case: SimCase, pay: Extraction, app: Extraction, bureau: Extraction, when: datetime
) -> DecisionProposal:
    """The mock underwriter: income from the paystub, debt and score from the bureau;
    approve if DTI <= 43% and score >= 620, else deny."""
    r = case.reports
    dti = round(r.bureau_debt / r.paystub_income, 4)
    claims = (
        Claim(
            id="clm_income",
            field="applicant.monthly_income",
            value=r.paystub_income,
            unit="USD",
            evidence_ids=(pay.by_content("Gross pay").id,),
        ),
        Claim(
            id="clm_debt",
            field="applicant.monthly_debt",
            value=r.bureau_debt,
            unit="USD",
            evidence_ids=(bureau.by_pointer("/body/monthly_obligations").id,),
        ),
        Claim(
            id="clm_dti",
            field="applicant.dti",
            value=dti,
            derived_from=("clm_debt", "clm_income"),
            derivation="dti_v1",
        ),
        Claim(
            id="clm_score",
            field="bureau.credit_score",
            value=r.bureau_score,
            evidence_ids=(bureau.by_pointer("/body/score").id,),
        ),
        Claim(
            id="clm_amount",
            field="loan.amount",
            value=float(case.truth.loan_amount),
            unit="USD",
            evidence_ids=(app.by_pointer("/loan_amount").id,),
        ),
    )
    approve = dti <= 0.43 and r.bureau_score >= 620
    return DecisionProposal(
        id=f"prop_loan_{case.index}",
        agent_id="mock-underwriter",
        agent_version="0.7.0",
        task=Task(kind="loan_underwriting", case_id=case.case_id),
        proposed_decision="approve" if approve else "deny",
        claims=claims,
        evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
        rationale=Rationale(
            text="DTI and credit score against the 43% and 620 limits [clm_income].",
            cited_ids=("clm_income",),
        ),
        submitted_at=when,
    )


# ---------------------------------------------------------------------- the run


@dataclass(frozen=True)
class Row:
    index: int
    case_id: str
    trace_id: str
    degraded: bool
    proposed: str
    verdict: str
    defaulted: bool
    correct: bool | None
    raw: float
    calibrated: float | None  # prequential: the model fitted before this outcome
    method: str  # calibration method in force when the case was decided
    reliability: dict[str, float]  # posterior mean per source type after this outcome

    @property
    def shown(self) -> float:
        """What a user would be shown: the calibrated probability if active, else the score."""
        return self.calibrated if self.calibrated is not None else self.raw


@dataclass(frozen=True)
class Block:
    start: int
    n: int
    accuracy: float
    mean_raw: float
    mean_shown: float
    ece_raw: float
    ece_shown: float
    brier_raw: float
    brier_shown: float
    calibrated_share: float


@dataclass
class Run:
    rows: list[Row]
    world: LoanWorld
    log: LogReport
    replays: dict[str, str] = field(default_factory=dict)
    methods: list[str] = field(default_factory=list)  # calibration methods in ledger order
    ledger_entries: int = 0
    priors_versions: int = 0

    def blocks(self, size: int = BLOCK) -> list[Block]:
        out = []
        for start in range(0, len(self.rows), size):
            rows = [r for r in self.rows[start : start + size] if r.correct is not None]
            labels = [bool(r.correct) for r in rows]
            raw = [r.raw for r in rows]
            shown = [r.shown for r in rows]
            n = len(rows)
            out.append(
                Block(
                    start=start,
                    n=n,
                    accuracy=round(sum(labels) / n, 4),
                    mean_raw=round(sum(raw) / n, 4),
                    mean_shown=round(sum(shown) / n, 4),
                    ece_raw=round(ece(raw, labels), 4),
                    ece_shown=round(ece(shown, labels), 4),
                    brier_raw=round(brier(raw, labels), 4),
                    brier_shown=round(brier(shown, labels), 4),
                    calibrated_share=round(sum(r.calibrated is not None for r in rows) / n, 4),
                )
            )
        return out

    def reliability_at(self, index: int, source_type: str) -> float:
        return self.rows[index].reliability[source_type]


def run(db: Database, n: int = 800, world: LoanWorld | None = None) -> Run:
    world = world or LoanWorld()
    now = {"t": START}
    repo = GraphRepository(db, clock=lambda: now["t"])
    base = SourceRegistry.from_yaml(PLUGINS / "source_priors" / "loan.yaml")
    packs = PackRegistry.from_dir(PLUGINS / "verification_packs")
    loop = LearningLoop(repo, base, default_outcome_adapters(), packs=packs, clock=lambda: now["t"])
    store = InMemoryEvidenceStore()
    pipeline = default_pipeline(
        store,
        policies=PolicyRegistry.from_dir(PLUGINS / "policy_packs"),
        packs=packs,
        reliability=base,
        clock=lambda: now["t"],
    )
    rows: list[Row] = []
    for i in range(n):
        case = world.case(i)
        now["t"] = START + timedelta(days=i)
        registry = loop.registry()
        if pipeline.component_versions.source_priors != registry.version:
            pipeline = pipeline.with_reliability(registry)
        model = loop.calibration()
        result = pipeline.audit(case_file(case, store))
        repo.save(result.trace)
        now["t"] = START + timedelta(days=i + 365)
        fb = loop.record(
            OutcomeReport(
                trace_id=result.trace_id,
                adapter="loan_repayment",
                payload={"defaulted": case.defaulted, "revealed_facts": case.revealed_facts()},
                observed_at=now["t"],
                reported_by="simulator",
            )
        )
        learned = loop.registry()
        rows.append(
            Row(
                index=i,
                case_id=case.case_id,
                trace_id=result.trace_id,
                degraded=case.bureau_degraded,
                proposed=result.proposed_decision.value,
                verdict=result.verdict.value,
                defaulted=case.defaulted,
                correct=fb.record.proposal_correct,
                raw=fb.record.raw_confidence,
                calibrated=fb.record.calibrated_confidence,
                method=model.method.value if model is not None else CalibrationMethod.NONE.value,
                reliability={t: round(learned.prior(t).prior.mean, 6) for t in SOURCE_TYPES},
            )
        )
    out = Run(rows=rows, world=world, log=verify_log(db))
    entries = loop.ledger()
    out.ledger_entries = len(entries)
    out.methods = [e.calibration.after.method.value for e in entries if e.calibration is not None]
    out.priors_versions = len(SourceRegistry.stored_versions(db))
    # Audits made under learned reliability must replay identically from their traces.
    for row in (rows[n // 2], rows[-1]):
        trace = repo.load_trace(row.trace_id)
        report = replay(trace, lambda s, tr=trace: pipeline_for(tr, s, db))
        out.replays[trace.case_id] = report.status.value
    return out


# ---------------------------------------------------------------------- acceptance


def mismatches(r: Run, block: int = BLOCK) -> list[str]:
    """Pre-registered acceptance checks (fixed before the run's numbers were seen)."""
    problems: list[str] = []
    blocks = r.blocks(block)
    first, last = blocks[0], blocks[-1]
    if not last.ece_shown < first.ece_shown:
        problems.append(f"shown ECE did not fall: first {first.ece_shown}, last {last.ece_shown}")
    if not last.ece_shown < last.ece_raw:
        problems.append(f"last block: calibrated ECE {last.ece_shown} >= raw {last.ece_raw}")
    seen = list(dict.fromkeys(r.methods))
    if seen[:1] != ["none"] or "platt" not in seen or "isotonic" not in seen:
        problems.append(f"calibration methods {seen}: expected none -> platt -> isotonic")
    d = r.world.degrade_at
    if d >= len(r.rows):
        problems.append("the run ends before the bureau degrades")
        return problems
    drop = r.reliability_at(d - 1, DEGRADING) - r.reliability_at(len(r.rows) - 1, DEGRADING)
    if drop < 0.1:
        problems.append(f"{DEGRADING} reliability fell only {drop:.3f} after degrading")
    for t in SOURCE_TYPES:
        if t == DEGRADING:
            continue
        moved = abs(r.reliability_at(d - 1, t) - r.reliability_at(len(r.rows) - 1, t))
        if moved >= drop / 2:
            problems.append(f"{t} moved {moved:.3f} after the bureau degraded (bureau {drop:.3f})")
    if not r.log.ok:
        problems.append("audit log does not verify: " + "; ".join(r.log.errors[:3]))
    bad = {k: v for k, v in r.replays.items() if v != "identical"}
    if bad:
        problems.append(f"replays not identical: {bad}")
    return problems


# ---------------------------------------------------------------------- report: data


def rows_csv(r: Run) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        [
            "index",
            "case_id",
            "bureau_degraded",
            "proposed",
            "verdict",
            "defaulted",
            "proposal_correct",
            "raw_confidence",
            "calibrated_confidence",
            "calibration_method",
            *[f"reliability_{t}" for t in SOURCE_TYPES],
        ]
    )
    for x in r.rows:
        w.writerow(
            [
                x.index,
                x.case_id,
                int(x.degraded),
                x.proposed,
                x.verdict,
                int(x.defaulted),
                "" if x.correct is None else int(x.correct),
                f"{x.raw:.6f}",
                "" if x.calibrated is None else f"{x.calibrated:.6f}",
                x.method,
                *[f"{x.reliability[t]:.6f}" for t in SOURCE_TYPES],
            ]
        )
    return buf.getvalue()


def blocks_csv(blocks: list[Block]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    names = list(Block.__dataclass_fields__)
    w.writerow(names)
    for b in blocks:
        w.writerow([getattr(b, n) for n in names])
    return buf.getvalue()


# ---------------------------------------------------------------------- report: SVG

#: Reference palette slots 1-3 (validated all-pairs in light and dark), text inks, grid.
LIGHT = {"s1": "#257de0", "s2": "#f47230", "s3": "#00b894", "bg": "#ffffff", "ink": "#191919",
         "ink2": "#666666", "grid": "#e5e5e5"}  # fmt: skip
DARK = {"s1": "#338ced", "s2": "#e76624", "s3": "#00a888", "bg": "#191919", "ink": "#efefef",
        "ink2": "#9c9c9c", "grid": "#333333"}  # fmt: skip


def _style() -> str:
    def block(p: dict[str, str]) -> str:
        return (
            f"--s1:{p['s1']};--s2:{p['s2']};--s3:{p['s3']};--bg:{p['bg']};"
            f"--ink:{p['ink']};--ink2:{p['ink2']};--grid:{p['grid']};"
        )

    return (
        "<style>"
        f"svg{{{block(LIGHT)}}}"
        f"@media (prefers-color-scheme: dark){{svg{{{block(DARK)}}}}}"
        "text{font-family:system-ui,-apple-system,Segoe UI,sans-serif;fill:var(--ink)}"
        ".muted{fill:var(--ink2)}.grid{stroke:var(--grid);stroke-width:1}"
        ".line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}"
        "</style>"
    )


def line_chart(
    title: str,
    series: list[tuple[str, str, list[tuple[float, float]]]],
    *,
    x_label: str,
    y_label: str,
    y_max: float,
    y_min: float = 0.0,
    marker_x: float | None = None,
    marker_label: str = "",
    points: bool = False,
    width: int = 720,
    height: int = 360,
) -> str:
    """A static line chart: one y-axis, hairline grid, legend + direct end labels."""
    left, right, top, bottom = 56, 56, 72, 48
    pw, ph = width - left - right, height - top - bottom
    xs = [x for _, _, pts in series for x, _ in pts]
    x0, x1 = min(xs), max(xs)

    def sx(x: float) -> float:
        return left + (x - x0) / (x1 - x0 or 1) * pw

    def sy(y: float) -> float:
        return top + (1 - (y - y_min) / (y_max - y_min)) * ph

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{title}">',
        _style(),
        f'<rect width="{width}" height="{height}" fill="var(--bg)"/>',
        f'<text x="{left}" y="24" font-size="15" font-weight="600">{title}</text>',
    ]
    ticks = 5
    for k in range(ticks + 1):
        y = y_min + (y_max - y_min) * k / ticks
        out.append(
            f'<line class="grid" x1="{left}" x2="{left + pw}" y1="{sy(y):.1f}" y2="{sy(y):.1f}"/>'
        )
        out.append(
            f'<text class="muted" x="{left - 8}" y="{sy(y) + 4:.1f}" font-size="11" '
            f'text-anchor="end">{y:.2f}</text>'
        )
    for k in range(5):
        x = x0 + (x1 - x0) * k / 4
        out.append(
            f'<text class="muted" x="{sx(x):.1f}" y="{top + ph + 18}" font-size="11" '
            f'text-anchor="middle">{round(x, -1):.0f}</text>'
        )
    out.append(
        f'<text class="muted" x="{left + pw / 2:.1f}" y="{height - 8}" font-size="12" '
        f'text-anchor="middle">{x_label}</text>'
    )
    out.append(
        f'<text class="muted" x="14" y="{top + ph / 2:.1f}" font-size="12" text-anchor="middle" '
        f'transform="rotate(-90 14 {top + ph / 2:.1f})">{y_label}</text>'
    )
    if marker_x is not None:
        mx = sx(marker_x)
        out.append(
            f'<line x1="{mx:.1f}" x2="{mx:.1f}" y1="{top}" y2="{top + ph}" '
            'stroke="var(--ink2)" stroke-width="1"/>'
        )
        out.append(
            f'<text class="muted" x="{mx + 4:.1f}" y="{top + 12}" font-size="11">'
            f"{marker_label}</text>"
        )
    # legend: one row under the title, clear of the end labels
    lx = left
    for name, color, _ in series:
        out.append(
            f'<line x1="{lx}" x2="{lx + 18}" y1="46" y2="46" '
            f'stroke="var(--{color})" stroke-width="2" stroke-linecap="round"/>'
        )
        out.append(f'<text x="{lx + 24}" y="50" font-size="12">{name}</text>')
        lx += 24 + 7 * len(name) + 24
    for name, color, pts in series:
        path = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in pts)
        out.append(f'<polyline class="line" stroke="var(--{color})" points="{path}"/>')
        if points:
            for x, y in pts:
                out.append(
                    f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="4" fill="var(--{color})" '
                    f'stroke="var(--bg)" stroke-width="2"><title>{name}: {y:.3f} at {x:.0f}'
                    "</title></circle>"
                )
        lx, ly = pts[-1]
        out.append(
            f'<text x="{sx(lx) + 8:.1f}" y="{sy(ly) + 4:.1f}" font-size="11">{ly:.2f}</text>'
        )
    out.append("</svg>")
    return "\n".join(out) + "\n"


def calibration_svg(r: Run) -> str:
    blocks = r.blocks()
    mid = [b.start + BLOCK / 2 for b in blocks]
    return line_chart(
        "Calibration error per block of 100 cases (lower is better)",
        [
            ("raw score", "s1", [(x, b.ece_raw) for x, b in zip(mid, blocks, strict=True)]),
            (
                "shown (calibrated)",
                "s2",
                [(x, b.ece_shown) for x, b in zip(mid, blocks, strict=True)],
            ),
        ],
        x_label="case number (block midpoint)",
        y_label="expected calibration error",
        y_max=max(0.5, math.ceil(max(max(b.ece_raw, b.ece_shown) for b in blocks) * 10) / 10),
        marker_x=r.world.degrade_at,
        marker_label="bureau degrades",
        points=True,
    )


def reliability_svg(r: Run) -> str:
    names = {
        "paystub": "paystub",
        "db.loan_applications": "application",
        "api.credit_bureau": "credit bureau",
    }
    colors = {"paystub": "s1", "db.loan_applications": "s3", "api.credit_bureau": "s2"}
    return line_chart(
        "Learned source reliability (posterior mean) after each outcome",
        [
            (names[t], colors[t], [(x.index, x.reliability[t]) for x in r.rows])
            for t in SOURCE_TYPES
        ],
        x_label="case number",
        y_label="posterior mean reliability",
        y_min=0.5,
        y_max=1.0,
        marker_x=r.world.degrade_at,
        marker_label="bureau degrades",
    )


# ---------------------------------------------------------------------- report: markdown


def report_md(r: Run) -> str:
    blocks = r.blocks()
    end = len(r.rows) - 1
    d = min(r.world.degrade_at, end)  # a run too short to degrade compares against its end
    lines = [
        "# Phase 7: learning from outcomes (longitudinal run)",
        "",
        "Generated by `uv run python -m demos.phase7_learning --report docs/reports`; do not",
        "edit by hand (a test regenerates it). Synthetic data: a simulated loan world with",
        f"hidden ground truth, {len(r.rows)} cases, seed {r.world.seed}; the credit bureau's",
        f"data feed degrades at case {d}. Every calibrated value is a prequential forecast",
        "(the model was fitted before that outcome arrived). Statistical choices and limits:",
        "[PHASE7_DECISIONS.md](../PHASE7_DECISIONS.md).",
        "",
        "## Calibration error per block",
        "",
        "![Calibration error per block](phase7/calibration.svg)",
        "",
        "*Raw* is the uncalibrated score read as if it were a probability; *shown* is what a",
        "user would see: the calibrated probability once a model is active, else the raw",
        "score. ECE uses 10 equal-width bins; on 100 cases its noise floor is a few hundredths.",
        "",
        "| cases | judged | share correct | mean raw | mean shown | ECE raw | ECE shown "
        "| Brier raw | Brier shown | calibrated |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for b in blocks:
        lines.append(
            f"| {b.start}-{min(b.start + BLOCK, len(r.rows)) - 1} | {b.n} | {b.accuracy:.3f} "
            f"| {b.mean_raw:.3f} "
            f"| {b.mean_shown:.3f} | {b.ece_raw:.3f} | {b.ece_shown:.3f} | {b.brier_raw:.3f} "
            f"| {b.brier_shown:.3f} | {b.calibrated_share:.0%} |"
        )
    phases = (("before", r.rows[:d]), ("after", r.rows[d:]))
    lines += ["", "Before and after the bureau degrades:", "",
              "| cases | approve proposals | approvals right | denials right | share right "
              "| mean raw score | escalated |", "|---|---|---|---|---|---|---|"]  # fmt: skip
    for name, rows in phases:
        if not rows:
            continue
        ap = [x for x in rows if x.proposed == "approve" and x.correct is not None]
        de = [x for x in rows if x.proposed == "deny" and x.correct is not None]
        judged = ap + de

        def share(xs: list[Row]) -> str:
            return f"{sum(bool(x.correct) for x in xs) / len(xs):.3f}" if xs else "n/a"

        lines.append(
            f"| {name} ({len(rows)}) | {len(ap) / len(rows):.0%} | {share(ap)} | {share(de)} "
            f"| {share(judged)} | {sum(x.raw for x in rows) / len(rows):.3f} "
            f"| {sum(x.verdict == 'escalate_to_human' for x in rows) / len(rows):.0%} |"
        )
    lines += [
        "",
        "Why the raw score's error *grows* after the degradation: the stale bureau understates",
        "debt, so the agent approves more applicants, and in this world an approval is right",
        "far more often than a denial (a denial is judged right only if the applicant would",
        "have defaulted), so the share of right proposals rises. Meanwhile the raw score",
        "falls: the auditor learns to trust the bureau less, and the bureau's disagreements",
        "with the application stop resolving (more escalations). Score and outcome rate move",
        "apart; nothing but outcomes can notice that, which is what the calibrator is for. It",
        "lags by up to a window, so the calibrated error rises after the change before it falls.",
    ]
    tail = [x for x in r.rows[-300:] if x.correct is not None and x.calibrated is not None]
    lines += [
        "",
        "Reliability diagram, last 300 cases (mean predicted -> observed share correct, n):",
        "",
        "| | bins |",
        "|---|---|",
        "| raw | "
        + ", ".join(
            f"{p:.2f}->{o:.2f} ({n})"
            for p, o, n in reliability_bins([x.raw for x in tail], [bool(x.correct) for x in tail])
        )
        + " |",
        "| calibrated | "
        + ", ".join(
            f"{p:.2f}->{o:.2f} ({n})"
            for p, o, n in reliability_bins(
                [x.calibrated for x in tail if x.calibrated is not None],
                [bool(x.correct) for x in tail],
            )
        )
        + " |",
        "",
        "## Source reliability",
        "",
        "![Source reliability trajectories](phase7/reliability.svg)",
        "",
        "| source type | prior mean | before degradation (case "
        f"{d - 1}) | end (case {end}) | change after degradation |",
        "|---|---|---|---|---|",
    ]
    for t in SOURCE_TYPES:
        before, after = r.reliability_at(d - 1, t), r.reliability_at(end, t)
        prior = SourceRegistry.from_yaml(PLUGINS / "source_priors" / "loan.yaml").prior(t)
        lines.append(
            f"| {t} | {prior.prior.mean:.3f} | {before:.3f} | {after:.3f} | {after - before:+.3f} |"
        )
    verdicts: dict[str, int] = {}
    for x in r.rows:
        verdicts[x.verdict] = verdicts.get(x.verdict, 0) + 1
    lines += [
        "",
        "## Run",
        "",
        f"- verdicts: {', '.join(f'{k} {v}' for k, v in sorted(verdicts.items()))}",
        f"- calibration methods over the run: {' -> '.join(dict.fromkeys(r.methods))}",
        f"- learning-ledger entries: {r.ledger_entries}; reliability registry snapshots: "
        f"{r.priors_versions}",
        f"- audit log: {'verifies' if r.log.ok else 'FAILED'} ({r.log.entries} entries)",
        "- replays of audits made under learned reliability: "
        + ", ".join(f"{k} {v}" for k, v in r.replays.items()),
        "",
        "Data: [longitudinal.csv](phase7/longitudinal.csv) (one row per case),",
        "[blocks.csv](phase7/blocks.csv) (the table above).",
        "",
    ]
    return "\n".join(lines)


def write_report(r: Run, directory: Path) -> list[Path]:
    sub = directory / "phase7"
    sub.mkdir(parents=True, exist_ok=True)
    files = {
        sub / "longitudinal.csv": rows_csv(r),
        sub / "blocks.csv": blocks_csv(r.blocks()),
        sub / "calibration.svg": calibration_svg(r),
        sub / "reliability.svg": reliability_svg(r),
        directory / "phase7_learning.md": report_md(r),
    }
    for path, text in files.items():
        path.write_text(text, encoding="utf-8", newline="\n")
    return list(files)


# ---------------------------------------------------------------------- CLI


def render(r: Run) -> str:
    lines = [f"{'cases':<10}{'correct':>9}{'ECE raw':>9}{'ECE shown':>11}{'calibrated':>12}"]
    for b in r.blocks():
        lines.append(
            f"{b.start:>4}-{min(b.start + BLOCK, len(r.rows)) - 1:<5}"
            f"{b.accuracy:>9.3f}{b.ece_raw:>9.3f}"
            f"{b.ece_shown:>11.3f}{b.calibrated_share:>12.0%}"
        )
    end = len(r.rows) - 1
    d = min(r.world.degrade_at, end)
    lines.append("")
    lines.append(f"reliability (posterior mean) at case {d - 1} -> case {end}:")
    for t in SOURCE_TYPES:
        lines.append(f"  {t:<22}{r.reliability_at(d - 1, t):.3f} -> {r.reliability_at(end, t):.3f}")
    lines.append(f"calibration methods: {' -> '.join(dict.fromkeys(r.methods))}")
    lines.append(f"audit log: {'OK' if r.log.ok else 'FAILED'}; replays: {r.replays}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cases", type=int, default=800)
    parser.add_argument("--db", help="keep the audit database at this path")
    parser.add_argument("--report", type=Path, help="write data, plots and report here")
    args = parser.parse_args(argv)
    with Database.at(args.db) if args.db else Database() as db:
        result = run(db, n=args.cases)
    print(render(result))
    if args.report:
        for p in write_report(result, args.report):
            print(f"wrote {p}")
    problems = mismatches(result)
    for p in problems:
        print(f"MISMATCH: {p}")
    print("acceptance: " + ("OK" if not problems else f"{len(problems)} problem(s)"))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
