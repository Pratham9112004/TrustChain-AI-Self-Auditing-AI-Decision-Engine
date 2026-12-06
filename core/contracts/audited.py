"""AuditedDecision: what an agent integration gets back from the auditor (ADR-014).

The SDK and ``POST /audit`` both return this. It wraps the full ``AuditTrace``, and
repeats the trace ID, the verdict, the proposed action and whether it may run at the top
level, so that a client in any language can act on the result without walking the trace.
The repeated fields must match the trace, so they can't disagree with it.
"""

from __future__ import annotations

from pydantic import Field, model_validator

from core.contracts.common import Contract, Decision
from core.contracts.confidence import SelfConsistency
from core.contracts.ids import TraceId
from core.contracts.proposal import DecisionProposal
from core.contracts.trace import AuditTrace
from core.contracts.verdict import VerdictCode


class AuditedDecision(Contract):
    trace_id: TraceId = Field(description="Same as trace.trace_id.")
    verdict: VerdictCode = Field(description="The auditor's ruling (trace.verdict.code).")
    proposed_decision: Decision = Field(description="The action the agent proposed.")
    may_execute: bool = Field(
        description="True for ALLOW and ALLOW_WITH_WARNINGS: the proposed action may run."
    )
    trace: AuditTrace

    @property
    def requires_human(self) -> bool:
        """True when nothing may execute until a human has reviewed the case."""
        return self.verdict is VerdictCode.ESCALATE_TO_HUMAN

    @property
    def blocked(self) -> bool:
        return self.verdict is VerdictCode.BLOCK

    @classmethod
    def from_trace(cls, trace: AuditTrace) -> AuditedDecision:
        vd = trace.verdict
        return cls(
            trace_id=trace.trace_id,
            verdict=vd.code,
            proposed_decision=vd.proposed_decision,
            may_execute=vd.may_execute,
            trace=trace,
        )

    @model_validator(mode="after")
    def _matches_trace(self) -> AuditedDecision:
        vd = self.trace.verdict
        if self.trace_id != self.trace.trace_id:
            raise ValueError(f"trace_id {self.trace_id} != trace.trace_id {self.trace.trace_id}")
        if self.verdict is not vd.code:
            raise ValueError(f"verdict {self.verdict} != trace verdict {vd.code}")
        if self.proposed_decision is not vd.proposed_decision:
            raise ValueError("proposed_decision does not match the trace")
        if self.may_execute != vd.may_execute:
            raise ValueError(f"may_execute must be {vd.may_execute} for {vd.code}")
        if self.trace.summary is None:
            raise ValueError("an audited decision carries a plain-language summary")
        return self


class AuditRequest(Contract):
    """``POST /audit/sampled``: a proposal plus re-runs of the same agent on the same
    task, for the self-consistency component of confidence (ADR-029)."""

    proposal: DecisionProposal
    samples: tuple[DecisionProposal, ...] = Field(
        min_length=1, description="Re-runs of the agent, sampled at temperature > 0."
    )

    @model_validator(mode="after")
    def _same_agent_and_task(self) -> AuditRequest:
        SelfConsistency.from_proposals(self.proposal, self.samples)  # raises on a mismatch
        return self
