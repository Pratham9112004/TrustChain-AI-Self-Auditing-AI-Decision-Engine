"""AuditedDecision: what an agent integration gets back from the auditor (ADR-014).

The SDK and ``POST /audit`` both return this. It wraps the full ``AuditTrace``, and
repeats the trace ID and the final decision at the top level so that a client in any
language can act on the result without walking the trace. The repeated fields must match
the trace, so they can't disagree with it.
"""

from __future__ import annotations

from pydantic import Field, model_validator

from core.contracts.common import Contract, Decision
from core.contracts.confidence import SelfConsistency
from core.contracts.ids import TraceId
from core.contracts.proposal import DecisionProposal
from core.contracts.trace import AuditTrace
from core.contracts.verdict import Verdict


class AuditedDecision(Contract):
    trace_id: TraceId = Field(description="Same as trace.trace_id.")
    decision: Decision = Field(description="The auditor's final decision (trace.verdict).")
    trace: AuditTrace

    @property
    def verdict(self) -> Verdict:
        return self.trace.verdict

    @property
    def requires_human(self) -> bool:
        """True when nothing may execute until a human has reviewed the case."""
        return self.decision is Decision.ESCALATE_TO_HUMAN

    @classmethod
    def from_trace(cls, trace: AuditTrace) -> AuditedDecision:
        return cls(trace_id=trace.trace_id, decision=trace.verdict.decision, trace=trace)

    @model_validator(mode="after")
    def _matches_trace(self) -> AuditedDecision:
        if self.trace_id != self.trace.trace_id:
            raise ValueError(f"trace_id {self.trace_id} != trace.trace_id {self.trace.trace_id}")
        if self.decision is not self.trace.verdict.decision:
            raise ValueError(
                f"decision {self.decision} != trace verdict {self.trace.verdict.decision}"
            )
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
