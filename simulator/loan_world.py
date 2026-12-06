"""A synthetic loan world with hidden ground truth, for longitudinal learning runs.

Each case has a **true** applicant (monthly income, monthly debt, credit score) and a
default probability that follows from it. Three sources report on the applicant, each
with its own error process:

- **paystub** (monthly income): right 95% of the time; otherwise an edited scan that
  inflates income by 15-35%;
- **application** (annual income, monthly debt), typed in by the applicant: income is
  sometimes rounded to the nearest 1,000, debt is understated 25% of the time;
- **credit bureau** (monthly debt, credit score): a system of record, wrong ~3% of the
  time, **until case ``degrade_at``**, when its data feed goes stale: from then on its
  debt figure is understated 60% of the time and its score is stale 40% of the time.

Nothing on the auditor side may import this module (it holds the ground truth). A
driver (``demos/phase7_learning.py``) builds the case files from the *reports*, and
reveals the *truth* only as outcomes, after the decision.

Every case is drawn from its own ``random.Random(f"{seed}:{index}")``, so case ``i`` is
the same whatever else is run, on any platform.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass


@dataclass(frozen=True)
class Truth:
    monthly_income: float
    monthly_debt: float
    credit_score: int
    loan_amount: int

    @property
    def dti(self) -> float:
        return self.monthly_debt / self.monthly_income


@dataclass(frozen=True)
class Reports:
    """What each source says (possibly wrong)."""

    paystub_income: float
    app_annual_income: float
    app_monthly_debt: float
    bureau_debt: float
    bureau_score: int


@dataclass(frozen=True)
class SimCase:
    index: int
    case_id: str
    truth: Truth
    reports: Reports
    p_default: float
    defaulted: bool
    bureau_degraded: bool

    def revealed_facts(self) -> dict[str, float | int]:
        """What the outcome reveals once the loan has run its course."""
        return {
            "applicant.monthly_income": self.truth.monthly_income,
            "applicant.annual_income": round(self.truth.monthly_income * 12, 2),
            "applicant.monthly_debt": self.truth.monthly_debt,
            "bureau.credit_score": self.truth.credit_score,
        }


def _round10(x: float) -> float:
    return float(round(x / 10) * 10)


def default_probability(truth: Truth) -> float:
    """Logistic in the true debt-to-income ratio and credit score."""
    z = -2.2 + 9.0 * (truth.dti - 0.35) - 0.012 * (truth.credit_score - 680)
    return 1.0 / (1.0 + math.exp(-z))


@dataclass(frozen=True)
class LoanWorld:
    seed: int = 7
    degrade_at: int = 400
    paystub_error: float = 0.05
    app_round_income: float = 0.2
    app_understate_debt: float = 0.25
    bureau_debt_error: float = 0.03
    bureau_score_error: float = 0.02
    bureau_debt_error_degraded: float = 0.6
    bureau_score_error_degraded: float = 0.4

    def case(self, index: int) -> SimCase:
        rng = random.Random(f"{self.seed}:{index}")
        income = _round10(rng.uniform(3000, 9000))
        debt = _round10(income * rng.uniform(0.10, 0.55))
        score = int(min(820, max(520, round(rng.gauss(690, 50)))))
        amount = rng.randrange(5000, 45001, 1000)
        truth = Truth(income, debt, score, amount)

        degraded = index >= self.degrade_at
        paystub = income
        if rng.random() < self.paystub_error:
            paystub = _round10(income * rng.uniform(1.15, 1.35))
        annual = round(income * 12, 2)
        if rng.random() < self.app_round_income:
            annual = float(round(annual / 1000) * 1000)
        app_debt = debt
        if rng.random() < self.app_understate_debt:
            app_debt = _round10(debt * rng.uniform(0.5, 0.85))
        debt_err = self.bureau_debt_error_degraded if degraded else self.bureau_debt_error
        score_err = self.bureau_score_error_degraded if degraded else self.bureau_score_error
        bureau_debt = debt
        if rng.random() < debt_err:
            bureau_debt = _round10(debt * rng.uniform(0.4, 0.8))
        bureau_score = score
        if rng.random() < score_err:
            bureau_score = int(min(850, score + rng.randint(30, 90)))

        p = default_probability(truth)
        return SimCase(
            index=index,
            case_id=f"LOAN-{10000 + index}",
            truth=truth,
            reports=Reports(paystub, annual, app_debt, bureau_debt, bureau_score),
            p_default=p,
            defaulted=rng.random() < p,
            bureau_degraded=degraded,
        )
