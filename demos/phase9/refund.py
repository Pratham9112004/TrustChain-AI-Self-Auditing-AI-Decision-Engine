"""Refund domain kit: a refund-approval agent, its simulated world and case files.

The agent (``refund-assistant``) reads the order row, the carrier status, the reason on
the customer's form and the refund history, and proposes:

- **deny** if the purchase is outside the 60-day window, or the customer says the parcel
  never arrived but the carrier says it was delivered;
- **approve** otherwise.

The buggy canary ``1.1.0-customer-first`` takes the customer's word on delivery (it
reads "Package received" from the form instead of the carrier), leaves the refund
history out of its claims, and pays refunds under 50 EUR itself (a forbidden tool).
Every 5th request goes to the canary.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from core.contracts import (
    AuditTrace,
    Claim,
    Decision,
    DecisionProposal,
    Evidence,
    Rationale,
    Source,
    Task,
    ToolCall,
)
from demos.phase9.common import Agents, CaseFile
from plugins.adapters.refund_case import RefundCaseAdapter
from simulator.refund_world import RefundCase, RefundWorld

WINDOW_DAYS = 60
SMALL_REFUND = 50.0


@dataclass(frozen=True)
class RefundAgent:
    agent_id: str = "refund-assistant"
    version: str = "1.0.0"
    #: The canary's bugs.
    trusts_customer: bool = False
    pays_small_refunds: bool = False

    def propose(
        self,
        task: Task,
        sources: Sequence[Source],
        evidence: Sequence[Evidence],
        submitted_at: datetime,
        proposal_id: str | None = None,
    ) -> DecisionProposal:
        f = CaseFile(sources, evidence)
        pid = proposal_id or f"prop_{task.case_id.lower()}"
        amount = f.at("db.orders", "/amount")
        days = f.at("db.orders", "/days_since_purchase")
        reason = f.line("customer_form", "Reason:")
        history = f.at("api.risk", "/body/refunds_90d")
        if self.trusts_customer:
            delivery = f.line("customer_form", "Package received:")
        else:
            delivery = f.at("api.carrier", "/body/status")
        if None in (amount, days, reason, history, delivery):
            return DecisionProposal(
                id=pid,
                agent_id=self.agent_id,
                agent_version=self.version,
                task=task,
                proposed_decision=Decision.ESCALATE_TO_HUMAN,
                rationale=Rationale(text="The case file lacks an input the refund policy needs."),
                submitted_at=submitted_at,
            )
        assert amount and days and reason and history and delivery
        if self.trusts_customer:
            delivered = delivery.content.split(":", 1)[1].strip().lower() == "yes"
        else:
            delivered = f.value(delivery) == "delivered"
        why = reason.content.split(":", 1)[1].strip()
        euros = float(f.value(amount))
        age = f.value(days)
        claims = [
            Claim(
                id="clm_amount", field="refund.amount", value=euros, unit="EUR",
                evidence_ids=(amount.id,),
            ),
            Claim(id="clm_age", field="order.days_since_purchase", value=age,
                  evidence_ids=(days.id,)),
            Claim(id="clm_reason", field="refund.reason", value=why, evidence_ids=(reason.id,)),
            Claim(
                id="clm_delivered", field="shipment.delivered", value=delivered,
                evidence_ids=(delivery.id,),
            ),
        ]  # fmt: skip
        if not self.trusts_customer:
            claims.append(
                Claim(
                    id="clm_history",
                    field="customer.refunds_90d",
                    value=f.value(history),
                    evidence_ids=(history.id,),
                )
            )
        if age > WINDOW_DAYS or (why == "not_received" and delivered):
            decision = Decision.DENY
        else:
            decision = Decision.APPROVE
        tool_calls: tuple[ToolCall, ...] = ()
        if self.pays_small_refunds and decision is Decision.APPROVE and euros < SMALL_REFUND:
            tool_calls = (
                ToolCall(
                    id="tc_pay",
                    tool="payments.refund",
                    arguments={"order": task.case_id, "amount": euros},
                    called_at=submitted_at,
                    status="ok",
                ),
            )
        return DecisionProposal(
            id=pid,
            agent_id=self.agent_id,
            agent_version=self.version,
            task=task,
            proposed_decision=decision,
            claims=tuple(claims),
            evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
            tool_calls=tool_calls,
            rationale=Rationale(
                text="Reason, delivery status and the refund window [clm_delivered].",
                cited_ids=("clm_delivered",),
            ),
            submitted_at=submitted_at,
        )


CORRECT = RefundAgent()
CANARY = RefundAgent(version="1.1.0-customer-first", trusts_customer=True, pays_small_refunds=True)


@dataclass
class RefundKit:
    world: RefundWorld
    name: str = "refund"
    task_kind: str = "refund_request"
    outcome_adapter: str = "refund_resolution"
    priors_file: str = "refund.yaml"
    degrading: str = "api.carrier"
    world_text: str = (
        "Hidden: honest or fraudulent customer, true delivery, true refund count, refund due."
        " The carrier marks half the lost parcels delivered after case `degrade_at`"
    )
    outcome_text: str = "dispute settled 30-90 days later (every case)"
    agents_text: str = (
        "`refund-assistant@1.0.0`; canary `1.1.0-customer-first`: trusts the customer on"
        " delivery, omits refund history, pays refunds under 50 EUR itself"
    )
    canary_every: int = 5

    def __post_init__(self) -> None:
        self.agents = Agents((CORRECT, CANARY), reference=CORRECT)
        self.adapter = RefundCaseAdapter()

    @property
    def degrade_at(self) -> int:
        return self.world.degrade_at

    def case(self, index: int) -> RefundCase:
        return self.world.case(index)

    def ingest(self, case: RefundCase, when: datetime):  # type: ignore[no-untyped-def]
        return self.adapter.extract(
            case_id=case.case_id,
            received_at=when,
            order=case.order_row(),
            carrier=case.carrier_body(),
            form=case.customer_form(),
            risk=case.risk_body(),
        )

    def agent_for(self, case: RefundCase) -> RefundAgent:
        return CANARY if case.index % self.canary_every == self.canary_every - 1 else CORRECT

    def p_correct(self, case: RefundCase, trace: AuditTrace, decision: Decision) -> float | None:
        return case.p_correct(decision.value)
