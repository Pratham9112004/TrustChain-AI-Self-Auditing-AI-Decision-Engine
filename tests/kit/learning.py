"""Learning from outcomes over a seeded stream of ``select_service`` decisions.

For each case of a ``ServiceWorld``:

1. the case file (requirements, register row, registry response) is built from what the
   **sources report**, which may be wrong;
2. a mock selector proposes to adopt (``approve``) or reject (``deny``) from the
   requirements and the registry;
3. the full auditor audits it, weighing sources by the reliability **learned so far**,
   and the audit is stored and logged;
4. the world reveals the outcome through the generic ``revealed_decision`` adapter: the
   right decision (adopting was wrong iff the service was rolled back) and the true
   figures. The learning loop updates source reliability and refits the calibrator.

At ``degrade_at`` the registry's billing feed goes stale. ``mismatches`` holds the
pre-registered acceptance checks: calibration error ends below where it started and below
the raw score's; the calibrator goes none -> Platt -> isotonic; the registry's
reliability falls by at least 0.1 after it degrades while every other source moves less
than half as much; the audit log verifies; audits made under learned reliability replay
identically.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from cli.catalog import pipeline_for
from core.contracts import Claim, DecisionProposal, OutcomeReport, Rationale, Task
from core.contracts.calibration import CalibrationMethod, brier, ece
from core.engine import EvidenceStore, InMemoryEvidenceStore, default_pipeline
from core.feedback import LearningLoop
from core.graph import GraphRepository
from core.ledger import LogReport, verify_log
from core.replay import replay
from core.storage import Database
from plugins.outcomes import default_outcome_adapters
from tests.kit import PLUGINS, packs, policies, priors
from tests.kit.service import TASK_KIND, register, registry, requirements
from tests.kit.world import ServiceWorld, SimCase

START = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
SOURCE_TYPES = ("doc.requirements", "db.decision_register", "api.vendor_registry")
DEGRADING = "api.vendor_registry"
BLOCK = 100


def outcome_report(
    trace_id: str,
    regressed: bool,
    facts: dict[str, Any],
    observed_at: datetime,
    **payload: object,
) -> OutcomeReport:
    """What happened, through the shipped generic adapter: adopting was the wrong call
    iff the service was rolled back. ``payload`` overrides fields (to send a bad one)."""
    body = {
        "correct_decision": "deny" if regressed else "approve",
        "revealed_facts": facts,
        **payload,
    }
    return OutcomeReport(
        trace_id=trace_id,
        adapter="revealed_decision",
        payload=body,
        observed_at=observed_at,
        reported_by="kit-world",
    )


def case_file(case: SimCase, store: EvidenceStore) -> DecisionProposal:
    """Ingest what the sources report, and the mock selector's proposal built from them."""
    when = START + timedelta(days=case.index)
    r, name, cid = case.reports, f"Team {case.index}", case.case_id
    req = requirements(cid, r.requirements_budget, owner=name, when=when, extracted=when)
    reg = register(
        cid,
        when=when,
        extracted=when,
        owner=name,
        vendor="Northwind Cloud",
        annual_budget=r.register_annual_budget,
        contract_value=case.truth.contract_value,
        monthly_cost=r.register_monthly_cost,
        purpose="Event streaming",
    )
    api = registry(
        cid, score=r.registry_score, monthly_cost=r.registry_cost, when=when, extracted=when
    )
    for x in (req, reg, api):
        store.ingest(x)
    share = round(r.registry_cost / r.requirements_budget, 4)
    claims = (
        Claim(
            id="clm_budget",
            field="project.monthly_budget",
            value=r.requirements_budget,
            unit="USD",
            evidence_ids=(req.by_content("Monthly budget").id,),
        ),
        Claim(
            id="clm_cost",
            field="service.monthly_cost",
            value=r.registry_cost,
            unit="USD",
            evidence_ids=(api.by_pointer("/body/monthly_cost").id,),
        ),
        Claim(
            id="clm_share",
            field="service.cost_share",
            value=share,
            derived_from=("clm_cost", "clm_budget"),
            derivation="cost_share_v1",
        ),
        Claim(
            id="clm_trust",
            field="registry.trust_score",
            value=r.registry_score,
            evidence_ids=(api.by_pointer("/body/score").id,),
        ),
        Claim(
            id="clm_contract",
            field="service.contract_value",
            value=float(case.truth.contract_value),
            unit="USD",
            evidence_ids=(reg.by_pointer("/contract_value").id,),
        ),
    )
    adopt = share <= 0.43 and r.registry_score >= 620
    return DecisionProposal(
        id=f"prop_svc_{case.index}",
        agent_id="mock-selector",
        agent_version="0.7.0",
        task=Task(kind=TASK_KIND, case_id=cid),
        proposed_decision="approve" if adopt else "deny",
        claims=claims,
        evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
        rationale=Rationale(
            text="Cost share and trust score against the 43% and 620 limits [clm_budget].",
            cited_ids=("clm_budget",),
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
    regressed: bool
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
    ece_raw: float
    ece_shown: float
    brier_raw: float
    brier_shown: float


@dataclass
class Run:
    rows: list[Row]
    world: ServiceWorld
    log: LogReport
    replays: dict[str, str] = field(default_factory=dict)
    methods: list[str] = field(default_factory=list)  # calibration methods in ledger order

    def blocks(self, size: int = BLOCK) -> list[Block]:
        out = []
        for start in range(0, len(self.rows), size):
            rows = [r for r in self.rows[start : start + size] if r.correct is not None]
            labels = [bool(r.correct) for r in rows]
            raw = [r.raw for r in rows]
            shown = [r.shown for r in rows]
            out.append(
                Block(
                    start=start,
                    n=len(rows),
                    ece_raw=round(ece(raw, labels), 4),
                    ece_shown=round(ece(shown, labels), 4),
                    brier_raw=round(brier(raw, labels), 4),
                    brier_shown=round(brier(shown, labels), 4),
                )
            )
        return out

    def reliability_at(self, index: int, source_type: str) -> float:
        return self.rows[index].reliability[source_type]


def run(db: Database, n: int = 800, world: ServiceWorld | None = None) -> Run:
    world = world or ServiceWorld()
    now = {"t": START}
    repo = GraphRepository(db, clock=lambda: now["t"])
    base = priors("service")
    loop = LearningLoop(
        repo, base, default_outcome_adapters(), packs=packs(), clock=lambda: now["t"]
    )
    store = InMemoryEvidenceStore()
    pipeline = default_pipeline(
        store, policies=policies(), packs=packs(), reliability=base, clock=lambda: now["t"]
    )
    rows: list[Row] = []
    for i in range(n):
        case = world.case(i)
        now["t"] = START + timedelta(days=i)
        learned_so_far = loop.registry()
        if pipeline.component_versions.source_priors != learned_so_far.version:
            pipeline = pipeline.with_reliability(learned_so_far)
        model = loop.calibration()
        result = pipeline.audit(case_file(case, store))
        repo.save(result.trace)
        now["t"] = START + timedelta(days=i + 90)
        fb = loop.record(
            outcome_report(result.trace_id, case.regressed, case.revealed_facts(), now["t"])
        )
        learned = loop.registry()
        rows.append(
            Row(
                index=i,
                case_id=case.case_id,
                trace_id=result.trace_id,
                degraded=case.registry_degraded,
                proposed=result.proposed_decision.value,
                verdict=result.verdict.value,
                regressed=case.regressed,
                correct=fb.record.proposal_correct,
                raw=fb.record.raw_confidence,
                calibrated=fb.record.calibrated_confidence,
                method=model.method.value if model is not None else CalibrationMethod.NONE.value,
                reliability={t: round(learned.prior(t).prior.mean, 6) for t in SOURCE_TYPES},
            )
        )
    out = Run(rows=rows, world=world, log=verify_log(db))
    out.methods = [
        e.calibration.after.method.value for e in loop.ledger() if e.calibration is not None
    ]
    # Audits made under learned reliability must replay identically from their traces.
    for row in (rows[n // 2], rows[-1]):
        trace = repo.load_trace(row.trace_id)
        report = replay(trace, lambda s, tr=trace: pipeline_for(tr, s, db, plugins=PLUGINS))
        out.replays[trace.case_id] = report.status.value
    return out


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
        problems.append("the run ends before the registry degrades")
        return problems
    drop = r.reliability_at(d - 1, DEGRADING) - r.reliability_at(len(r.rows) - 1, DEGRADING)
    if drop < 0.1:
        problems.append(f"{DEGRADING} reliability fell only {drop:.3f} after degrading")
    for t in SOURCE_TYPES:
        if t == DEGRADING:
            continue
        moved = abs(r.reliability_at(d - 1, t) - r.reliability_at(len(r.rows) - 1, t))
        if moved >= drop / 2:
            problems.append(f"{t} moved {moved:.3f} after the registry degraded ({drop:.3f})")
    if not r.log.ok:
        problems.append("audit log does not verify: " + "; ".join(r.log.errors[:3]))
    bad = {k: v for k, v in r.replays.items() if v != "identical"}
    if bad:
        problems.append(f"replays not identical: {bad}")
    return problems
