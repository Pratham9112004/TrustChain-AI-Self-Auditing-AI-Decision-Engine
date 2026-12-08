"""DecisionProposal: what an AI agent submits to the auditor (ADR-002).

The proposal is *untrusted input*. Its validators only check that it is well-formed
(IDs unique, internal references resolve). Whether its claims are true, its citations
exist, or its decision is allowed is the auditor's job, and the answers are recorded in
the AuditTrace as findings, not raised as errors here.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from core.contracts.action import ProposedAction
from core.contracts.common import (
    CaseId,
    ContentHash,
    Contract,
    Decision,
    NonEmptyText,
    Slug,
    Version,
)
from core.contracts.evidence import Claim, derivation_cycles
from core.contracts.hashing import canonical_json, content_hash
from core.contracts.ids import (
    AGENT_PREFIXES,
    STORE_PREFIXES,
    EvidenceId,
    IdPrefix,
    ProposalId,
    SourceId,
    ToolCallId,
    kind_of,
)
from core.contracts.rationale import Rationale

#: What an agent rationale may cite: its own nodes, store records and policy rules.
#: It cannot cite auditor nodes; it has never seen them.
AGENT_CITABLE = AGENT_PREFIXES | STORE_PREFIXES | {IdPrefix.RULE}


class Task(Contract):
    """What the agent was asked to decide."""

    kind: Slug = Field(description="Task type; selects the domain plugin and policy pack.")
    case_id: CaseId
    description: NonEmptyText | None = None


class ToolCallStatus(StrEnum):
    OK = "ok"
    ERROR = "error"


class ToolCall(Contract):
    """A tool invocation the agent *reports* having made. The auditor checks its outputs."""

    id: ToolCallId
    tool: Slug = Field(description="Tool name, e.g. 'vendor_registry.lookup'.")
    tool_version: Version | None = None
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    called_at: AwareDatetime
    status: ToolCallStatus
    output_hash: ContentHash | None = Field(
        default=None, description="Hash of the raw tool output, as the agent saw it."
    )
    result_source_ids: tuple[SourceId, ...] = Field(
        default=(), description="Store sources the tool output was ingested as."
    )

    @model_validator(mode="after")
    def _consistent(self) -> ToolCall:
        if self.status is ToolCallStatus.ERROR and (self.result_source_ids or self.output_hash):
            raise ValueError(f"tool call {self.id}: a failed call cannot have outputs")
        return self


class DecisionProposal(Contract):
    id: ProposalId
    agent_id: Slug = Field(description="Which agent proposed this, e.g. 'coding-agent'.")
    agent_version: Version
    task: Task
    proposed_decision: Decision
    claims: tuple[Claim, ...] = Field(default=(), description="The agent's claims ('clm_' ids).")
    evidence_refs: tuple[EvidenceId, ...] = Field(
        default=(), description="Every evidence item the agent consulted (its bibliography)."
    )
    tool_calls: tuple[ToolCall, ...] = ()
    action: ProposedAction | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description=(
            "The concrete action the decision would carry out (a command, a file write), "
            "if any; judged by action rules. Left out of the stored JSON when absent."
        ),
    )
    rationale: Rationale
    context: dict[str, JsonValue] = Field(
        default_factory=dict,
        description="Free-form agent context. Recorded and hashed, never used to decide.",
    )
    submitted_at: AwareDatetime

    def content_hash(self) -> str:
        """Hash of the proposal exactly as submitted; binds a trace to it (ADR-004)."""
        return content_hash(canonical_json(self.model_dump(mode="json")))

    def local_ids(self) -> set[str]:
        """IDs the agent minted in this proposal."""
        return {self.id, *(c.id for c in self.claims), *(t.id for t in self.tool_calls)}

    def external_refs(self) -> tuple[str, ...]:
        """IDs the agent references outside its own proposal, sorted.

        These are store records (cited evidence, tool-call result sources) and policy
        rules the rationale cites. The auditor must resolve them in the proposal's case;
        whatever does not resolve becomes ``AuditTrace.unresolved_refs`` (ADR-006).
        """
        refs = {*self.evidence_refs, *self.rationale.cited_ids}
        for c in self.claims:
            refs.update(c.evidence_ids)
        for t in self.tool_calls:
            refs.update(t.result_source_ids)
        return tuple(sorted(refs - self.local_ids()))

    @model_validator(mode="after")
    def _well_formed(self) -> DecisionProposal:
        errors: list[str] = []
        errors += [
            f"claim {c.id}: agent claims must use the 'clm_' prefix"
            for c in self.claims
            if c.author is not IdPrefix.AGENT_CLAIM
        ]
        minted = [self.id, *(c.id for c in self.claims), *(t.id for t in self.tool_calls)]
        if len(set(minted)) != len(minted):
            errors.append("duplicate ids among proposal, claims and tool calls")
        if len(set(self.evidence_refs)) != len(self.evidence_refs):
            errors.append("duplicate evidence_refs")

        claim_ids = {c.id for c in self.claims}
        refs = set(self.evidence_refs)
        for c in self.claims:
            errors += [
                f"claim {c.id}: derived_from unknown claim {d}"
                for d in c.derived_from
                if d not in claim_ids
            ]
            errors += [
                f"claim {c.id}: cites {e}, which is not in evidence_refs"
                for e in c.evidence_ids
                if e not in refs
            ]
        errors += [
            f"claim {c} is part of a derivation cycle" for c in derivation_cycles(self.claims)
        ]

        local = self.local_ids()
        for cid in self.rationale.cited_ids:
            kind = kind_of(cid)
            if kind not in AGENT_CITABLE:
                errors.append(f"rationale cites {cid}: an agent cannot cite '{kind}' nodes")
            elif kind in AGENT_PREFIXES and cid not in local:
                errors.append(f"rationale cites {cid}, which is not in this proposal")

        if errors:
            raise ValueError("malformed proposal:\n  - " + "\n  - ".join(errors))
        return self
