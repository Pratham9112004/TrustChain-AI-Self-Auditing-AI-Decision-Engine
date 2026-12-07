"""A loan world with **planted causes**: every planted case goes wrong for one known reason.

Used to test error attribution (Phase 8): the attribution never sees the planted label;
the test compares its answer with it. The world is a variant of ``loan_world`` with two
extra true facts the credit bureau reports (a prior default, open collections) and two
switches that create causes no single case shows:

- a **risk cliff**: true default risk jumps for debt-to-income ratios just under the
  policy's 43% limit (``cliff``), so a tighter limit is the better policy (POLICY_GAP);
- a **hidden risk** factor no source reports (``hidden_risk``), so approvals default
  far more often than the auditor's evidence suggests; only outcome-calibrated
  confidence can notice (MISCALIBRATION).

Warm-up cases (``warmup(i)``) follow the ordinary error processes of ``loan_world`` and
build the outcome history (calibration, reliability, policy backtests). Planted cases
(``planted(cause, k)``) are drawn so that exactly the planted defect is present, and
re-drawn (deterministically) until the outcome shows the error, which is the only kind
of case attribution is asked to explain. The causes:

- ``bad_evidence``: the paystub inflates income; no other source states monthly income;
- ``missing_evidence``: the applicant has a prior default the bureau response omits;
- ``unresolved_conflict``: the application understates debt, the bureau has it right,
  and the auditor leaves the conflict open, escalating a loan that turns out fine;
- ``policy_gap``: true facts inside the policy limits, in the risk cliff;
- ``agent_reasoning_error``: a buggy agent version ignores the credit-score floor for
  low debt ratios (the auditor blocks it; the proposal was wrong);
- ``miscalibration``: a clean approval in the hidden-risk world;
- ``irreducible_noise``: a clean, low-risk approval that defaults anyway.

Nothing on the auditor side may import this module (it holds the ground truth).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from enum import StrEnum

#: Planted cases are re-drawn at most this many times to show the error.
MAX_DRAWS = 5000


class Plant(StrEnum):
    NONE = "none"  # a warm-up case: whatever happens, happens
    BAD_EVIDENCE = "bad_evidence"
    MISSING_EVIDENCE = "missing_evidence"
    UNRESOLVED_CONFLICT = "unresolved_conflict"
    POLICY_GAP = "policy_gap"
    AGENT_REASONING_ERROR = "agent_reasoning_error"
    MISCALIBRATION = "miscalibration"
    IRREDUCIBLE_NOISE = "irreducible_noise"


@dataclass(frozen=True)
class PlantedTruth:
    monthly_income: float
    monthly_debt: float
    credit_score: int
    loan_amount: int
    has_default: bool

    @property
    def dti(self) -> float:
        return self.monthly_debt / self.monthly_income


@dataclass(frozen=True)
class PlantedReports:
    """What each source says (possibly wrong); ``bureau_has_default`` None: omitted."""

    paystub_income: float
    app_annual_income: float
    app_monthly_debt: float
    bureau_debt: float
    bureau_score: int
    bureau_has_default: bool | None


@dataclass(frozen=True)
class PlantedCase:
    index: int
    case_id: str
    plant: Plant
    truth: PlantedTruth
    reports: PlantedReports
    p_default: float
    defaulted: bool
    buggy_agent: bool = False

    def revealed_facts(self) -> dict[str, float | int | bool]:
        """Every true fact the sources report on (the simulator hides nothing)."""
        t = self.truth
        return {
            "applicant.monthly_income": t.monthly_income,
            "applicant.annual_income": round(t.monthly_income * 12, 2),
            "applicant.monthly_debt": t.monthly_debt,
            "bureau.credit_score": t.credit_score,
            "bureau.has_default": t.has_default,
        }


def _round10(x: float) -> float:
    return float(round(x / 10) * 10)


@dataclass(frozen=True)
class PlantedLoanWorld:
    seed: int = 8
    #: Debt-to-income band, under the 43% limit, where true risk jumps by ``cliff_z``.
    cliff_low: float = 0.387
    cliff_high: float = 0.43
    cliff_z: float = 0.0
    #: Added to every applicant's risk; no source reports it.
    hidden_risk_z: float = 0.0
    #: Warm-up cases drawn in the cliff band (so short histories can test a policy).
    band_share: float = 0.15
    #: Warm-up applicants: debt ratio and score ranges.
    dti_range: tuple[float, float] = (0.10, 0.55)
    score_mean: float = 690.0
    prior_default_rate: float = 0.03
    prior_default_z: float = 2.5
    paystub_error: float = 0.05
    app_round_income: float = 0.2
    app_understate_debt: float = 0.25
    bureau_debt_error: float = 0.03
    bureau_score_error: float = 0.02
    #: Warm-up cases from this index on see a stale bureau feed (as in ``loan_world``).
    degrade_at: int | None = None
    bureau_debt_error_degraded: float = 0.6

    def p_default(self, truth: PlantedTruth) -> float:
        z = -2.2 + 9.0 * (truth.dti - 0.35) - 0.012 * (truth.credit_score - 680)
        if self.cliff_low < truth.dti <= self.cliff_high:
            z += self.cliff_z
        if truth.has_default:
            z += self.prior_default_z
        z += self.hidden_risk_z
        return 1.0 / (1.0 + math.exp(-z))

    # ------------------------------------------------------------------ warm-up

    def warmup(self, index: int) -> PlantedCase:
        rng = random.Random(f"{self.seed}:warmup:{index}")
        income = _round10(rng.uniform(3000, 9000))
        if rng.random() < self.band_share:
            ratio = rng.uniform(self.cliff_low + 0.001, self.cliff_high - 0.001)
        else:
            ratio = rng.uniform(*self.dti_range)
        debt = _round10(income * ratio)
        score = int(min(820, max(520, round(rng.gauss(self.score_mean, 50)))))
        truth = PlantedTruth(
            income,
            debt,
            score,
            rng.randrange(5000, 45001, 1000),
            rng.random() < self.prior_default_rate,
        )
        degraded = self.degrade_at is not None and index >= self.degrade_at
        paystub = income
        if rng.random() < self.paystub_error:
            paystub = _round10(income * rng.uniform(1.15, 1.35))
        annual = round(income * 12, 2)
        if rng.random() < self.app_round_income:
            annual = float(round(annual / 1000) * 1000)
        app_debt = debt
        if rng.random() < self.app_understate_debt:
            app_debt = _round10(debt * rng.uniform(0.5, 0.85))
        bureau_debt = debt
        if rng.random() < (self.bureau_debt_error_degraded if degraded else self.bureau_debt_error):
            bureau_debt = _round10(debt * rng.uniform(0.4, 0.8))
        bureau_score = score
        if rng.random() < self.bureau_score_error:
            bureau_score = int(min(850, score + rng.randint(30, 90)))
        reports = PlantedReports(
            paystub, annual, app_debt, bureau_debt, bureau_score, truth.has_default
        )
        p = self.p_default(truth)
        return PlantedCase(
            index=index,
            case_id=f"LOAN-W{index:05d}",
            plant=Plant.NONE,
            truth=truth,
            reports=reports,
            p_default=p,
            defaulted=rng.random() < p,
        )

    # ------------------------------------------------------------------ planted

    def planted(self, plant: Plant, k: int) -> PlantedCase:
        """The ``k``-th case of ``plant``: the defect present and the error realized."""
        if plant is Plant.NONE:
            raise ValueError("a planted case needs a cause")
        for draw in range(MAX_DRAWS):
            rng = random.Random(f"{self.seed}:planted:{plant.value}:{k}:{draw}")
            case = self._draw(plant, k, rng)
            if case is not None:
                return case
        raise RuntimeError(
            f"could not draw a {plant} case in {MAX_DRAWS} tries"
        )  # pragma: no cover

    def _clean(self, rng: random.Random, dti: tuple[float, float], score: tuple[int, int]):  # type: ignore[no-untyped-def]
        income = _round10(rng.uniform(3500, 8500))
        debt = _round10(income * rng.uniform(*dti))
        return income, debt, rng.randint(*score), rng.randrange(5000, 45001, 1000)

    def _draw(self, plant: Plant, k: int, rng: random.Random) -> PlantedCase | None:
        P = Plant
        buggy = False
        if plant in (P.IRREDUCIBLE_NOISE, P.MISCALIBRATION):
            income, debt, score, amount = self._clean(rng, (0.15, 0.30), (720, 800))
            truth = PlantedTruth(income, debt, score, amount, False)
            reports = PlantedReports(income, income * 12, debt, debt, score, False)
            want_default = True
        elif plant is P.BAD_EVIDENCE:
            income, debt, score, amount = self._clean(rng, (0.48, 0.58), (720, 800))
            truth = PlantedTruth(income, debt, score, amount, False)
            inflated = _round10(debt / rng.uniform(0.24, 0.32))  # the agent sees DTI 0.24-0.32
            reports = PlantedReports(inflated, income * 12, debt, debt, score, False)
            want_default = True
        elif plant is P.UNRESOLVED_CONFLICT:
            income, debt, score, amount = self._clean(rng, (0.20, 0.30), (720, 800))
            truth = PlantedTruth(income, debt, score, amount, False)
            understated = _round10(debt * rng.uniform(0.5, 0.7))
            reports = PlantedReports(income, income * 12, understated, debt, score, False)
            want_default = False  # a right approval the open conflict escalated
        elif plant is P.MISSING_EVIDENCE:
            income, debt, score, amount = self._clean(rng, (0.15, 0.30), (720, 800))
            truth = PlantedTruth(income, debt, score, amount, True)
            reports = PlantedReports(income, income * 12, debt, debt, score, None)
            want_default = True
        elif plant is P.POLICY_GAP:
            income = _round10(rng.uniform(3500, 8500))
            debt = _round10(income * rng.uniform(self.cliff_low + 0.008, self.cliff_high - 0.006))
            truth = PlantedTruth(
                income, debt, rng.randint(700, 780), rng.randrange(5000, 45001, 1000), False
            )
            if not self.cliff_low + 0.005 < truth.dti <= self.cliff_high - 0.005:
                return None
            reports = PlantedReports(income, income * 12, debt, debt, truth.credit_score, False)
            want_default = True
        else:  # agent reasoning error
            income, debt, score, amount = self._clean(rng, (0.10, 0.22), (560, 610))
            truth = PlantedTruth(income, debt, score, amount, False)
            reports = PlantedReports(income, income * 12, debt, debt, score, False)
            want_default = True
            buggy = True
        p = self.p_default(truth)
        defaulted = rng.random() < p
        if defaulted is not want_default:
            return None
        return PlantedCase(
            index=k,
            case_id=f"LOAN-{plant.value.upper().replace('_', '')[:12]}-{k:03d}",
            plant=plant,
            truth=truth,
            reports=reports,
            p_default=p,
            defaulted=defaulted,
            buggy_agent=buggy,
        )
