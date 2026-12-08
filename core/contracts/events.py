"""AuditEvent: what happens to an audit after its verdict (ADR-057).

A trace is final once written (ADR-009). What happens next is recorded as events that
point at it, append-only and covered by the hash-chained log:

- ``human_decision``: a person approved or rejected a decision the auditor sent to a
  human, and through which channel (a terminal, or the agent's client asking the user);
- ``superseded``: the agent resubmitted a revised decision; this audit is replaced;
- ``visibility``: who may see the readable record (shared with the team, or private),
  who decided, and why;
- ``outcome``: what later happened to the decision (it held up, was reverted...).

The current state of an audit (pending, approved, rejected, blocked, superseded) is a
fold over its events, never a mutable column.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field

from core.contracts.common import Contract, NonEmptyText
from core.contracts.ids import EventId, TraceId


class HumanChoice(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class ApprovalChannel(StrEnum):
    CLI = "cli"  # `trustchain approve|reject` in an interactive terminal
    MCP_ELICITATION = "mcp_elicitation"  # the agent's client asked the user (MCP elicitation)


class HumanDecision(Contract):
    kind: Literal["human_decision"] = "human_decision"
    choice: HumanChoice
    channel: ApprovalChannel
    actor: NonEmptyText = Field(description="Who answered, as far as the channel can tell.")
    note: NonEmptyText | None = None


class Superseded(Contract):
    kind: Literal["superseded"] = "superseded"
    by_trace_id: TraceId = Field(description="The audit of the revised decision.")


class Visibility(StrEnum):
    SHARED = "shared"  # may be committed and read by the team
    PRIVATE = "private"  # local only, never committed


class VisibilityActor(StrEnum):
    AUDITOR = "auditor"  # a confidentiality rule matched (or none did)
    AGENT = "agent"  # the agent flagged the decision as confidential
    USER = "user"  # a person moved the record


class VisibilityChange(Contract):
    kind: Literal["visibility"] = "visibility"
    visibility: Visibility
    actor: VisibilityActor
    reasons: tuple[NonEmptyText, ...] = ()


class OutcomeStatus(StrEnum):
    HELD_UP = "held_up"  # the decision worked as intended
    REVERTED = "reverted"  # it was undone
    FAILED = "failed"  # it caused a failure (tests, production, ...)
    OVERRULED = "overruled"  # a person later decided otherwise
    OTHER = "other"


class OutcomeReporter(StrEnum):
    AGENT = "agent"
    USER = "user"


class OutcomeNote(Contract):
    kind: Literal["outcome"] = "outcome"
    status: OutcomeStatus
    reported_by: OutcomeReporter
    note: NonEmptyText | None = None


EventBody = Annotated[
    HumanDecision | Superseded | VisibilityChange | OutcomeNote, Field(discriminator="kind")
]


class AuditEvent(Contract):
    id: EventId
    trace_id: TraceId
    seq: int = Field(ge=1, description="Position among this audit's events, from 1.")
    at: AwareDatetime
    body: EventBody
