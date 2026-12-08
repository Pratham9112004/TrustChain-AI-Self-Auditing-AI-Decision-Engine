"""ToolCapture: a tool call and its result, as the agent's harness observed them (ADR-064).

An integration that sits between the agent and its tools (for example a hook that runs
after every tool call) can record what a call was and what it returned. The agent does
not write these records, so they are a different kind of source from text the agent
pastes into a submission: the auditor may treat a captured command output as evidence it
did not get from the agent.

What a capture proves is narrow: this tool was called with this input, at this time, and
returned this text. It says nothing about whether the command was a meaningful test of
anything; the record shows the exact command so a person can judge that.

Large results are kept as a hash plus the first ``MAX_CAPTURED_TEXT`` characters; reads
of project files keep only the hash (the auditor re-reads files from disk itself).
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import AwareDatetime, Field, StringConstraints

from core.contracts.common import ContentHash, Contract, Slug
from core.contracts.ids import CaptureId

#: The most characters of a tool's result a capture keeps (the hash covers all of it).
MAX_CAPTURED_TEXT = 100_000
#: The most characters of a tool's input a capture keeps, per string value.
MAX_INPUT_TEXT = 20_000

ShortText = Annotated[str, StringConstraints(min_length=1, max_length=256)]


class ToolCapture(Contract):
    id: CaptureId
    observer: Slug = Field(description="What recorded it, e.g. 'claude_code.post_tool_use'.")
    session: ShortText = Field(description="The agent session the call belongs to.")
    call_id: ShortText = Field(description="The client's ID of the tool call.")
    tool: ShortText
    target: Annotated[str, StringConstraints(max_length=MAX_INPUT_TEXT)] | None = Field(
        default=None,
        description="What the call acted on: the command, path, URL or search pattern.",
    )
    input: dict[str, Any] = Field(description="The tool's input (long strings shortened).")
    ok: bool = Field(description="False when the tool reported a failure.")
    output: Annotated[str, StringConstraints(max_length=MAX_CAPTURED_TEXT)] | None = Field(
        default=None,
        description="The result text (its head, if longer than the cap); None if only hashed.",
    )
    output_hash: ContentHash = Field(description="sha256 of the whole result text.")
    output_chars: int = Field(ge=0, description="Length of the whole result text.")
    observed_at: AwareDatetime

    @property
    def truncated(self) -> bool:
        return self.output is not None and len(self.output) < self.output_chars
