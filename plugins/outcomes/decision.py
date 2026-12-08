"""Generic outcome adapters.

``RevealedDecisionAdapter``: the correct decision is revealed directly. Payload::

    {"correct_decision": "deny", "revealed_facts": {"quote.total": 412.5}}

e.g. a later review that found the quoted price was wrong. The proposal was right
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


# ---------------------------------------------------------------------- decision outcomes

#: What an outcome status says about going ahead with the decision. ``other`` says nothing.
GOING_AHEAD_WAS = {"held_up": "approve", "reverted": "deny", "failed": "deny", "overruled": "deny"}
OUTCOME_TARGET = "decision.went_ahead_rightly"


class _StatusPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["held_up", "reverted", "failed", "overruled"]
    revealed_facts: dict[str, ScalarValue] = {}


class DecisionOutcomeAdapter:
    """What happened after an agent went ahead with a decision, as a person reports it.

    Payload::

        {"status": "reverted", "revealed_facts": {"python.requires": ">=3.12"}}

    A decision is a proposal to go ahead (``approve``). It held up, so going ahead was
    right; it was reverted, failed or overruled, so it was wrong (the right call would
    have been not to go ahead as proposed). Revealed facts, if the person gives any, are
    checked against what the auditor read from each source, so reliability can learn.
    """

    name: ClassVar[str] = "decision_outcome"
    version: ClassVar[str] = "1.0.0"

    def outcome(self, report: OutcomeReport, trace: AuditTrace) -> Outcome:
        p = parse_payload(_StatusPayload, report.payload, self.name)
        return build_outcome(
            self.name,
            report,
            trace,
            target=OUTCOME_TARGET,
            actual=GOING_AHEAD_WAS[p.status],
            revealed=p.revealed_facts,
        )

    def judge(self, trace: AuditTrace, outcome: Outcome) -> bool | None:
        return self.judge_decision(trace.proposal.proposed_decision, outcome)

    def judge_decision(self, decision: Decision, outcome: Outcome) -> bool | None:
        if decision is Decision.ESCALATE_TO_HUMAN:
            return None
        return decision.value == outcome.actual
