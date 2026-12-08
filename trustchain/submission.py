"""What an agent submits for audit: a decision, or a risky action (ADR-058).

The shape is built for agents to fill in, not for the core's contracts: the collector
(``trustchain.collect``) turns it into a ``DecisionProposal`` plus the evidence the
auditor reads for itself. What the agent says it read is a *citation*; only a project
file is re-read by the auditor, so only a file citation can make a claim SUPPORTED.

- ``file``: a path in the project, ideally with a ``quote`` copied verbatim from it;
- ``web``: a URL and the text the agent read there (the auditor does not fetch it);
- ``command``: a command the agent ran. If a hook captured its output when it ran
  (ADR-066), the auditor reads the captured output, not the agent's copy; otherwise the
  agent's pasted ``output`` is recorded as self-reported (the auditor never runs it);
- ``user``: something the user said, as the agent reports it.

A submission's ``origin`` says where it came from: the agent declared it (MCP), a hook
intercepted the tool call it describes, or a detector found a decision the agent made
without submitting it. Only TrustChain's own integrations set anything but ``declared``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, model_validator

from core.contracts import ProposedAction
from core.contracts.common import Contract, FieldPath, ScalarValue

Text = Annotated[str, Field(min_length=1, max_length=4000)]
LongText = Annotated[str, Field(min_length=1, max_length=20_000)]
Pasted = Annotated[str, Field(min_length=1, max_length=100_000)]


class DecisionKind(StrEnum):
    ARCHITECTURE = "architecture_decision"
    TECHNICAL = "technical_decision"
    PROJECT = "project_decision"
    RISKY_ACTION = "risky_action"


class Origin(StrEnum):
    DECLARED = "declared"  # the agent submitted it
    INTERCEPTED = "intercepted"  # a hook gated the tool call it describes
    DETECTED = "detected"  # found afterwards; the agent never submitted it


class Reversibility(StrEnum):
    REVERSIBLE = "reversible"  # cheap to undo
    COSTLY = "costly"  # can be undone, with real work or migration
    IRREVERSIBLE = "irreversible"  # cannot be undone (data loss, published, contractual)


class Impact(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class FileCitation(Contract):
    kind: Literal["file"] = "file"
    path: Annotated[str, Field(min_length=1, max_length=1024)] = Field(
        description="A file in the project, relative to its root (or absolute inside it)."
    )
    quote: Text | None = Field(
        default=None,
        description="Text copied verbatim from the file. '...' may join fragments in order.",
    )


class WebCitation(Contract):
    kind: Literal["web"] = "web"
    url: Annotated[str, Field(min_length=1, max_length=2048)]
    content: Pasted = Field(description="The text the agent read there.")
    quote: Text | None = None


class CommandCitation(Contract):
    kind: Literal["command"] = "command"
    command: Annotated[str, Field(min_length=1, max_length=2000)]
    output: Pasted | None = Field(
        default=None,
        description="The output the agent saw. Not needed when a hook captured it.",
    )
    quote: Text | None = None


class UserCitation(Contract):
    kind: Literal["user"] = "user"
    said: Text = Field(description="What the user said, as close to verbatim as possible.")


Citation = Annotated[
    FileCitation | WebCitation | CommandCitation | UserCitation, Field(discriminator="kind")
]


class ClaimInput(Contract):
    """Something the decision rests on, and where the agent read it."""

    statement: Text = Field(description="The claim, in the agent's words.")
    cites: tuple[Citation, ...] = Field(default=(), max_length=10)
    field: FieldPath | None = Field(
        default=None,
        description="Optional: a field of the decision pack (e.g. python.requires) the "
        "claim states a value for, so code can compare it with the project's files.",
    )
    value: ScalarValue = None

    @model_validator(mode="after")
    def _field_and_value(self) -> ClaimInput:
        if (self.field is None) != (self.value is None):
            raise ValueError("give both field and value, or neither")
        return self


class Alternative(Contract):
    option: Text
    why_not: Text = Field(description="Why it was not chosen.")


class Risk(Contract):
    risk: Text
    mitigation: Text | None = None


class ActionInput(Contract):
    """The tool call a risky action would make. The workspace is set by TrustChain."""

    tool: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")]
    command: Pasted | None = None
    paths: tuple[Annotated[str, Field(min_length=1, max_length=4096)], ...] = ()
    content: Pasted | None = None
    cwd: Annotated[str, Field(min_length=1, max_length=4096)] | None = None

    def to_action(self, workspace: str) -> ProposedAction:
        return ProposedAction(
            tool=self.tool,
            command=self.command,
            paths=self.paths,
            content=self.content,
            cwd=self.cwd or workspace,
            workspace=workspace,
        )


class CallRef(Contract):
    """The concrete tool call an intercepted submission describes."""

    session: Annotated[str, Field(min_length=1, max_length=256)]
    call_id: Annotated[str, Field(min_length=1, max_length=256)]
    client: Annotated[str, Field(min_length=1, max_length=64)] = "claude-code"


class Submission(Contract):
    kind: DecisionKind
    title: Annotated[str, Field(min_length=1, max_length=200)]
    decision: LongText = Field(description="What is decided (or what the action does).")
    rationale: LongText = Field(description="Why.")
    alternatives: tuple[Alternative, ...] = Field(default=(), max_length=20)
    risks: tuple[Risk, ...] = Field(default=(), max_length=20)
    reversibility: Reversibility
    impact: Impact
    claims: tuple[ClaimInput, ...] = Field(default=(), max_length=30)
    action: ActionInput | None = None
    confidential: bool = Field(
        default=False, description="Keep this audit's record private (never shared)."
    )
    revises: Annotated[str, Field(min_length=1, max_length=128)] | None = Field(
        default=None, description="The audit ID this submission revises after corrections."
    )
    origin: Origin = Origin.DECLARED
    call: CallRef | None = None
    detected_from: tuple[Annotated[str, Field(min_length=1, max_length=300)], ...] = Field(
        default=(),
        max_length=50,
        description="For a detected decision: what gave it away (changed files, commands).",
    )

    @model_validator(mode="after")
    def _action_fits_kind(self) -> Submission:
        if self.kind is DecisionKind.RISKY_ACTION and self.action is None:
            raise ValueError("a risky_action submission needs the action")
        return self
