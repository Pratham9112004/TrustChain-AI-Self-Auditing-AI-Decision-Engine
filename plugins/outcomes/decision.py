"""Generic outcome adapter for any domain: the correct decision is revealed directly.

Payload::

    {"correct_decision": "deny", "revealed_facts": {"expense.amount": 412.5}}

e.g. a later expense audit that found the claim was fraudulent. The proposal was right
if it proposed the revealed decision; an escalation is not judged.
"""

from __future__ import annotations

from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict

from core.contracts import AuditTrace, Decision, Outcome, OutcomeReport
from core.contracts.common import ScalarValue
from plugins.outcomes._common import build_outcome, parse_payload

TARGET = "decision.correct"


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    correct_decision: Literal["approve", "deny"]
    revealed_facts: dict[str, ScalarValue] = {}


class RevealedDecisionAdapter:
    name: ClassVar[str] = "revealed_decision"
    version: ClassVar[str] = "1.0.0"

    def outcome(self, report: OutcomeReport, trace: AuditTrace) -> Outcome:
        p = parse_payload(_Payload, report.payload, self.name)
        return build_outcome(
            self.name,
            report,
            trace,
            target=TARGET,
            actual=p.correct_decision,
            revealed=p.revealed_facts,
        )

    def judge(self, trace: AuditTrace, outcome: Outcome) -> bool | None:
        return self.judge_decision(trace.proposal.proposed_decision, outcome)

    def judge_decision(self, decision: Decision, outcome: Outcome) -> bool | None:
        if decision is Decision.ESCALATE_TO_HUMAN:
            return None
        return decision.value == outcome.actual
