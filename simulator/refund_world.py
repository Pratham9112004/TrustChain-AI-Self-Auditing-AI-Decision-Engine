"""A synthetic e-commerce refund world with hidden ground truth and delayed outcomes.

Each case is a customer's refund request. The hidden truth: whether the customer is
honest, whether the parcel was really delivered, how many refunds the customer really
had in the last 90 days, and whether the refund is **due** (honest, inside the 60-day
window; 3% of honest claims turn out unfounded anyway, e.g. the parcel turns up).

Four sources report on the case, each with its own error process:

- **order system** (``orders`` row): the amount paid and the days since purchase; a
  system of record, always right;
- **carrier API** (delivery status): wrong 2% of the time for delivered parcels and 6%
  for lost ones, **until case ``degrade_at``**, when the carrier's new depot scanners
  start marking lost parcels as delivered (50% of them);
- **customer form** (text the customer typed): the reason, whether the parcel arrived,
  the amount requested. Fraudsters lie about receipt and sometimes inflate the amount;
- **risk service** (refunds in the last 90 days): wrong 3% of the time.

The outcome (did the refund turn out to be due, plus the true delivery status, refund
count and amount) is revealed by the dispute process **30 to 90 days after** the
request. ``p_due`` is the probability the refund is due *given every true fact a
perfect investigation would establish* (delivery, reason, refund count, window), so
what is left is noise no evidence could remove.

Nothing on the auditor side may import this module (it holds the ground truth). Every
case is drawn from its own ``random.Random(f"{seed}:{index}")``, so case ``i`` is the
same whatever else is run.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import timedelta

#: Share of fraudulent requests.
P_FRAUD = 0.15
#: Honest claims that turn out unfounded anyway (noise).
P_HONEST_UNFOUNDED = 0.03
#: Refund window, in days since purchase.
WINDOW_DAYS = 60
REASONS = ("not_received", "damaged", "wrong_item", "changed_mind")
HONEST_REASONS = (0.45, 0.33, 0.12, 0.10)
FRAUD_REASONS = (0.70, 0.30, 0.0, 0.0)
#: Refunds in the last 90 days (0..5): honest customers vs fraudsters.
HONEST_REFUNDS = (60, 22, 10, 5, 2, 1)
FRAUD_REFUNDS = (15, 20, 20, 20, 15, 10)


@dataclass(frozen=True)
class RefundTruth:
    honest: bool
    reason: str  # what the customer states (a fraudster's reason is a pretext)
    delivered: bool
    refunds_90d: int
    amount: float
    days_since_purchase: int
    due: bool


@dataclass(frozen=True)
class RefundReports:
    """What each source says (possibly wrong)."""

    carrier_status: str  # delivered / in_transit / lost
    form_received: str  # "yes" / "no"
    form_amount: float
    risk_refunds_90d: int


@dataclass(frozen=True)
class RefundCase:
    index: int
    case_id: str
    order_id: str
    customer_id: str
    truth: RefundTruth
    reports: RefundReports
    p_due: float
    carrier_degraded: bool
    reveal_after: timedelta

    def revealed_facts(self) -> dict[str, float | int | bool | str]:
        """What the dispute process establishes."""
        return {
            "shipment.delivered": self.truth.delivered,
            "customer.refunds_90d": self.truth.refunds_90d,
            "refund.amount": self.truth.amount,
        }

    def outcome_payload(self) -> dict[str, object]:
        """The ``refund_resolution`` outcome adapter's payload."""
        return {"refund_due": self.truth.due, "revealed_facts": self.revealed_facts()}

    def p_correct(self, decision: str) -> float | None:
        """P(``decision`` is right | every true fact). None for an escalation."""
        if decision == "approve":
            return self.p_due
        if decision == "deny":
            return 1.0 - self.p_due
        return None

    # the raw records, as the shop's systems would hand them over

    def order_row(self) -> dict[str, object]:
        return {
            "order_id": self.order_id,
            "customer_id": self.customer_id,
            "currency": "EUR",
            "amount": self.truth.amount,
            "days_since_purchase": self.truth.days_since_purchase,
        }

    def carrier_body(self) -> dict[str, object]:
        return {"tracking_id": f"TRK{self.index:07d}", "status": self.reports.carrier_status}

    def customer_form(self) -> str:
        return (
            f"Order: {self.order_id}\n"
            f"Reason: {self.truth.reason}\n"
            f"Package received: {self.reports.form_received}\n"
            f"Amount requested: {self.reports.form_amount:.2f} EUR\n"
            "Message: Please refund my order.\n"
        )

    def risk_body(self) -> dict[str, object]:
        return {"customer_id": self.customer_id, "refunds_90d": self.reports.risk_refunds_90d}


def p_honest(reason: str, delivered: bool, refunds: int) -> float:
    """P(honest | stated reason, true delivery, true refund count), by Bayes on the world's
    own generative model."""
    r = REASONS.index(reason)
    honest = (1 - P_FRAUD) * HONEST_REASONS[r] * HONEST_REFUNDS[refunds] / sum(HONEST_REFUNDS)
    # honest customers say "not received" only for parcels that really were not delivered
    honest *= (not delivered) if reason == "not_received" else delivered
    fraud = P_FRAUD * FRAUD_REASONS[r] * FRAUD_REFUNDS[refunds] / sum(FRAUD_REFUNDS)
    fraud *= delivered  # fraudsters' parcels were delivered
    total = honest + fraud
    return honest / total if total else 0.0


def p_due(truth: RefundTruth) -> float:
    if truth.days_since_purchase > WINDOW_DAYS:
        return 0.0
    honest = p_honest(truth.reason, truth.delivered, truth.refunds_90d)
    return honest * (1 - P_HONEST_UNFOUNDED)


@dataclass(frozen=True)
class RefundWorld:
    seed: int = 11
    degrade_at: int = 150
    carrier_wrong_delivered: float = 0.02
    carrier_wrong_lost: float = 0.06
    carrier_wrong_lost_degraded: float = 0.5
    risk_error: float = 0.03
    fraud_inflates: float = 0.3

    def case(self, index: int) -> RefundCase:
        rng = random.Random(f"{self.seed}:{index}")
        honest = rng.random() >= P_FRAUD
        weights = HONEST_REASONS if honest else FRAUD_REASONS
        reason = rng.choices(REASONS, weights)[0]
        delivered = not (honest and reason == "not_received")
        refunds = rng.choices(range(6), HONEST_REFUNDS if honest else FRAUD_REFUNDS)[0]
        tier = rng.random()
        if tier < 0.85:
            amount = round(rng.uniform(12, 240), 2)
        elif tier < 0.97:
            amount = round(rng.uniform(250, 900), 2)
        else:
            amount = round(rng.uniform(1000, 1800), 2)
        days = rng.randint(1, 70)
        unfounded = rng.random() < P_HONEST_UNFOUNDED
        due = honest and days <= WINDOW_DAYS and not unfounded
        truth = RefundTruth(honest, reason, delivered, refunds, amount, days, due)

        degraded = index >= self.degrade_at
        if delivered:
            status = "in_transit" if rng.random() < self.carrier_wrong_delivered else "delivered"
        else:
            wrong = self.carrier_wrong_lost_degraded if degraded else self.carrier_wrong_lost
            status = "delivered" if rng.random() < wrong else rng.choice(("lost", "in_transit"))
        received = "yes" if delivered else "no"
        if not honest and reason == "not_received":
            received = "no"  # the lie
        form_amount = amount
        if not honest and rng.random() < self.fraud_inflates:
            form_amount = round(amount * rng.uniform(1.2, 1.6), 2)
        risk = refunds
        if rng.random() < self.risk_error:
            risk = max(0, refunds - rng.randint(1, 2)) if refunds else 1
        reports = RefundReports(status, received, form_amount, risk)
        return RefundCase(
            index=index,
            case_id=f"RFD-{20000 + index}",
            order_id=f"ORD-{500000 + index}",
            customer_id=f"C{rng.randrange(10**6):06d}",
            truth=truth,
            reports=reports,
            p_due=p_due(truth),
            carrier_degraded=degraded,
            reveal_after=timedelta(days=rng.randint(30, 90)),
        )
