"""Synthetic service-selection worlds with hidden ground truth (test fixtures only).

A team proposes to adopt a hosted service for a project. Each case has a **true** state:
the project's monthly budget, the service's true monthly cost, the vendor's trust score,
the contract value and (in the planted world) whether the vendor had a major incident.
The chance that adopting the service goes wrong (it is rolled back within 90 days)
follows from that state. Three sources report on it, each with its own error process:

- **requirements doc** (monthly budget): right 95% of the time; otherwise an out-of-date
  copy that overstates the budget by 15-35%;
- **decision register** (annual budget, monthly cost), typed in by the proposing team:
  the budget is sometimes rounded to the nearest 1,000, the cost is understated 25% of
  the time;
- **vendor registry API** (monthly cost, trust score): a system of record, wrong ~3% of
  the time, until case ``degrade_at``, when its billing feed goes stale: from then on its
  cost figure is understated 60% of the time (``ServiceWorld`` also staling the score).

``ServiceWorld`` is the plain longitudinal stream for the learning tests.
``PlantedServiceWorld`` adds two true facts and two switches for the attribution tests:

- a **cost cliff**: the true risk jumps for cost shares just under the policy's 43%
  limit (``cliff_z``), so a tighter limit is the better policy (POLICY_GAP);
- a **hidden risk** no source reports (``hidden_risk_z``), so adoptions go wrong far more
  often than the evidence suggests; only calibrated confidence can notice (MISCALIBRATION).

Planted cases (``planted(cause, k)``) are drawn so that exactly the planted defect is
present, and re-drawn (deterministically) until the outcome shows the error:

- ``bad_evidence``: the requirements doc overstates the budget; no other source states it;
- ``missing_evidence``: the vendor had a major incident the registry response omits;
- ``unresolved_conflict``: the register understates the cost, the registry has it right,
  and the auditor leaves the conflict open, escalating a selection that turns out fine;
- ``policy_gap``: true facts inside the policy limits, in the cost cliff;
- ``agent_reasoning_error``: a buggy agent version ignores the trust-score floor for low
  cost shares (the auditor blocks it; the proposal was wrong);
- ``miscalibration``: a clean adoption in the hidden-risk world;
- ``irreducible_noise``: a clean, low-risk adoption that goes wrong anyway.

The auditor never imports this module: it holds the ground truth. A driver builds the
case files from the *reports* and reveals the *truth* only as outcomes, after the
decision. Every case is drawn from its own ``random.Random`` seeded with a string, so
case ``i`` is the same whatever else is run, on any platform.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from enum import StrEnum

#: Planted cases are re-drawn at most this many times to show the error.
MAX_DRAWS = 5000


def _round10(x: float) -> float:
    return float(round(x / 10) * 10)


# ---------------------------------------------------------------------- the plain stream


@dataclass(frozen=True)
class Truth:
    monthly_budget: float
    monthly_cost: float
    trust_score: int
    contract_value: int

    @property
    def cost_share(self) -> float:
        return self.monthly_cost / self.monthly_budget


@dataclass(frozen=True)
class Reports:
    """What each source says (possibly wrong)."""

    requirements_budget: float
    register_annual_budget: float
    register_monthly_cost: float
    registry_cost: float
    registry_score: int


@dataclass(frozen=True)
class SimCase:
    index: int
    case_id: str
    truth: Truth
    reports: Reports
    p_regress: float
    regressed: bool
    registry_degraded: bool

    def revealed_facts(self) -> dict[str, float | int]:
        """What the outcome reveals once the service has run for a quarter."""
        return {
            "project.monthly_budget": self.truth.monthly_budget,
            "project.annual_budget": round(self.truth.monthly_budget * 12, 2),
            "service.monthly_cost": self.truth.monthly_cost,
            "registry.trust_score": self.truth.trust_score,
        }


def regress_probability(truth: Truth) -> float:
    """Logistic in the true cost share and trust score."""
    z = -2.2 + 9.0 * (truth.cost_share - 0.35) - 0.012 * (truth.trust_score - 680)
    return 1.0 / (1.0 + math.exp(-z))


@dataclass(frozen=True)
class ServiceWorld:
    seed: int = 7
    degrade_at: int = 400
    requirements_error: float = 0.05
    register_round_budget: float = 0.2
    register_understate_cost: float = 0.25
    registry_cost_error: float = 0.03
    registry_score_error: float = 0.02
    registry_cost_error_degraded: float = 0.6
    registry_score_error_degraded: float = 0.4

    def case(self, index: int) -> SimCase:
        rng = random.Random(f"{self.seed}:{index}")
        budget = _round10(rng.uniform(3000, 9000))
        cost = _round10(budget * rng.uniform(0.10, 0.55))
        score = int(min(820, max(520, round(rng.gauss(690, 50)))))
        contract = rng.randrange(5000, 45001, 1000)
        truth = Truth(budget, cost, score, contract)

        degraded = index >= self.degrade_at
        stated = budget
        if rng.random() < self.requirements_error:
            stated = _round10(budget * rng.uniform(1.15, 1.35))
        annual = round(budget * 12, 2)
        if rng.random() < self.register_round_budget:
            annual = float(round(annual / 1000) * 1000)
        register_cost = cost
        if rng.random() < self.register_understate_cost:
            register_cost = _round10(cost * rng.uniform(0.5, 0.85))
        cost_err = self.registry_cost_error_degraded if degraded else self.registry_cost_error
        score_err = self.registry_score_error_degraded if degraded else self.registry_score_error
        registry_cost = cost
        if rng.random() < cost_err:
            registry_cost = _round10(cost * rng.uniform(0.4, 0.8))
        registry_score = score
        if rng.random() < score_err:
            registry_score = int(min(850, score + rng.randint(30, 90)))

        p = regress_probability(truth)
        return SimCase(
            index=index,
            case_id=f"SVC-{10000 + index}",
            truth=truth,
            reports=Reports(stated, annual, register_cost, registry_cost, registry_score),
            p_regress=p,
            regressed=rng.random() < p,
            registry_degraded=degraded,
        )


# ---------------------------------------------------------------------- planted causes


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
    monthly_budget: float
    monthly_cost: float
    trust_score: int
    contract_value: int
    has_incident: bool

    @property
    def cost_share(self) -> float:
        return self.monthly_cost / self.monthly_budget


@dataclass(frozen=True)
class PlantedReports:
    """What each source says (possibly wrong); ``registry_has_incident`` None: omitted."""

    requirements_budget: float
    register_annual_budget: float
    register_monthly_cost: float
    registry_cost: float
    registry_score: int
    registry_has_incident: bool | None


@dataclass(frozen=True)
class PlantedCase:
    index: int
    case_id: str
    plant: Plant
    truth: PlantedTruth
    reports: PlantedReports
    p_regress: float
    regressed: bool
    buggy_agent: bool = False

    def revealed_facts(self) -> dict[str, float | int | bool]:
        """Every true fact the sources report on (the world hides nothing)."""
        t = self.truth
        return {
            "project.monthly_budget": t.monthly_budget,
            "project.annual_budget": round(t.monthly_budget * 12, 2),
            "service.monthly_cost": t.monthly_cost,
            "registry.trust_score": t.trust_score,
            "registry.has_incident": t.has_incident,
        }


@dataclass(frozen=True)
class PlantedServiceWorld:
    seed: int = 8
    #: Cost-share band, under the 43% limit, where true risk jumps by ``cliff_z``.
    cliff_low: float = 0.387
    cliff_high: float = 0.43
    cliff_z: float = 0.0
    #: Added to every case's risk; no source reports it.
    hidden_risk_z: float = 0.0
    #: Warm-up cases drawn in the cliff band (so short histories can test a policy).
    band_share: float = 0.15
    #: Warm-up cases: cost-share and trust-score ranges.
    share_range: tuple[float, float] = (0.10, 0.55)
    score_mean: float = 690.0
    incident_rate: float = 0.03
    incident_z: float = 2.5
    requirements_error: float = 0.05
    register_round_budget: float = 0.2
    register_understate_cost: float = 0.25
    registry_cost_error: float = 0.03
    registry_score_error: float = 0.02
    #: Warm-up cases from this index on see a stale registry feed.
    degrade_at: int | None = None
    registry_cost_error_degraded: float = 0.6

    def p_regress(self, truth: PlantedTruth) -> float:
        z = -2.2 + 9.0 * (truth.cost_share - 0.35) - 0.012 * (truth.trust_score - 680)
        if self.cliff_low < truth.cost_share <= self.cliff_high:
            z += self.cliff_z
        if truth.has_incident:
            z += self.incident_z
        z += self.hidden_risk_z
        return 1.0 / (1.0 + math.exp(-z))

    # ------------------------------------------------------------------ warm-up

    def warmup(self, index: int) -> PlantedCase:
        rng = random.Random(f"{self.seed}:warmup:{index}")
        budget = _round10(rng.uniform(3000, 9000))
        if rng.random() < self.band_share:
            share = rng.uniform(self.cliff_low + 0.001, self.cliff_high - 0.001)
        else:
            share = rng.uniform(*self.share_range)
        cost = _round10(budget * share)
        score = int(min(820, max(520, round(rng.gauss(self.score_mean, 50)))))
        truth = PlantedTruth(
            budget,
            cost,
            score,
            rng.randrange(5000, 45001, 1000),
            rng.random() < self.incident_rate,
        )
        degraded = self.degrade_at is not None and index >= self.degrade_at
        stated = budget
        if rng.random() < self.requirements_error:
            stated = _round10(budget * rng.uniform(1.15, 1.35))
        annual = round(budget * 12, 2)
        if rng.random() < self.register_round_budget:
            annual = float(round(annual / 1000) * 1000)
        register_cost = cost
        if rng.random() < self.register_understate_cost:
            register_cost = _round10(cost * rng.uniform(0.5, 0.85))
        registry_cost = cost
        error = self.registry_cost_error_degraded if degraded else self.registry_cost_error
        if rng.random() < error:
            registry_cost = _round10(cost * rng.uniform(0.4, 0.8))
        registry_score = score
        if rng.random() < self.registry_score_error:
            registry_score = int(min(850, score + rng.randint(30, 90)))
        reports = PlantedReports(
            stated, annual, register_cost, registry_cost, registry_score, truth.has_incident
        )
        p = self.p_regress(truth)
        return PlantedCase(
            index=index,
            case_id=f"SVC-W{index:05d}",
            plant=Plant.NONE,
            truth=truth,
            reports=reports,
            p_regress=p,
            regressed=rng.random() < p,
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

    def _clean(
        self, rng: random.Random, share: tuple[float, float], score: tuple[int, int]
    ) -> tuple[float, float, int, int]:
        budget = _round10(rng.uniform(3500, 8500))
        cost = _round10(budget * rng.uniform(*share))
        return budget, cost, rng.randint(*score), rng.randrange(5000, 45001, 1000)

    def _draw(self, plant: Plant, k: int, rng: random.Random) -> PlantedCase | None:
        P = Plant
        buggy = False
        if plant in (P.IRREDUCIBLE_NOISE, P.MISCALIBRATION):
            budget, cost, score, value = self._clean(rng, (0.15, 0.30), (720, 800))
            truth = PlantedTruth(budget, cost, score, value, False)
            reports = PlantedReports(budget, budget * 12, cost, cost, score, False)
            want_regress = True
        elif plant is P.BAD_EVIDENCE:
            budget, cost, score, value = self._clean(rng, (0.48, 0.58), (720, 800))
            truth = PlantedTruth(budget, cost, score, value, False)
            overstated = _round10(cost / rng.uniform(0.24, 0.32))  # the agent sees 0.24-0.32
            reports = PlantedReports(overstated, budget * 12, cost, cost, score, False)
            want_regress = True
        elif plant is P.UNRESOLVED_CONFLICT:
            budget, cost, score, value = self._clean(rng, (0.20, 0.30), (720, 800))
            truth = PlantedTruth(budget, cost, score, value, False)
            understated = _round10(cost * rng.uniform(0.5, 0.7))
            reports = PlantedReports(budget, budget * 12, understated, cost, score, False)
            want_regress = False  # a right adoption the open conflict escalated
        elif plant is P.MISSING_EVIDENCE:
            budget, cost, score, value = self._clean(rng, (0.15, 0.30), (720, 800))
            truth = PlantedTruth(budget, cost, score, value, True)
            reports = PlantedReports(budget, budget * 12, cost, cost, score, None)
            want_regress = True
        elif plant is P.POLICY_GAP:
            budget = _round10(rng.uniform(3500, 8500))
            cost = _round10(budget * rng.uniform(self.cliff_low + 0.008, self.cliff_high - 0.006))
            truth = PlantedTruth(
                budget, cost, rng.randint(700, 780), rng.randrange(5000, 45001, 1000), False
            )
            if not self.cliff_low + 0.005 < truth.cost_share <= self.cliff_high - 0.005:
                return None
            reports = PlantedReports(budget, budget * 12, cost, cost, truth.trust_score, False)
            want_regress = True
        else:  # agent reasoning error
            budget, cost, score, value = self._clean(rng, (0.10, 0.22), (560, 610))
            truth = PlantedTruth(budget, cost, score, value, False)
            reports = PlantedReports(budget, budget * 12, cost, cost, score, False)
            want_regress = True
            buggy = True
        p = self.p_regress(truth)
        regressed = rng.random() < p
        if regressed is not want_regress:
            return None
        return PlantedCase(
            index=k,
            case_id=f"SVC-{plant.value.upper().replace('_', '')[:12]}-{k:03d}",
            plant=plant,
            truth=truth,
            reports=reports,
            p_regress=p,
            regressed=regressed,
            buggy_agent=buggy,
        )
