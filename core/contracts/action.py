"""ProposedAction: a concrete thing the agent wants to *do*, and how action rules match it.

A decision such as "use Postgres" changes nothing by itself; an action does: run this
shell command, write this file. A proposal may carry one ``ProposedAction``. Action rules
(``kind: action`` in a policy pack, ADR-053) match it by tool name, command text, the
paths it touches, whether a path leaves the workspace, and secrets in what it writes.

The matching is pure string work (``core.action_match``: no filesystem access, no
shell), so the trace can recompute every action finding from the proposal alone.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from core.action_match import (  # noqa: F401  (re-exported for callers and tests)
    command_paths,
    match_action,
    normalize_path,
    tool_matches,
    touched_paths,
)
from core.contracts.common import Contract

#: The longest command or written content an audit accepts. Larger writes must be split:
#: an action the auditor could only partly read is not audited.
MAX_ACTION_TEXT = 100_000

ToolName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")]
PathText = Annotated[str, StringConstraints(min_length=1, max_length=1024)]


class ProposedAction(Contract):
    """What the agent wants to run or write. Recorded in the proposal and hashed with it."""

    tool: ToolName = Field(description="The tool that would run it, e.g. 'Bash', 'Write'.")
    command: Annotated[str, StringConstraints(min_length=1, max_length=MAX_ACTION_TEXT)] | None = (
        Field(default=None, description="The shell command, for a command-running tool.")
    )
    paths: tuple[PathText, ...] = Field(
        default=(), description="Files or directories the action reads, writes or deletes."
    )
    content: Annotated[str, StringConstraints(max_length=MAX_ACTION_TEXT)] | None = Field(
        default=None, description="Text the action would write, for a file-writing tool."
    )
    cwd: PathText | None = Field(
        default=None,
        description="Absolute directory the action runs in; relative paths start here.",
    )
    workspace: PathText | None = Field(
        default=None,
        description=(
            "Absolute project root, set by the integration (not the agent). Paths that "
            "normalise outside it are 'outside the workspace'."
        ),
    )

    @model_validator(mode="after")
    def _does_something(self) -> ProposedAction:
        if self.command is None and not self.paths and self.content is None:
            raise ValueError("an action needs a command, paths or content")
        return self


# ---------------------------------------------------------------------- matching
# The matching itself lives in ``core.action_match`` (standard library only), so a hook
# can run the same checks without loading the contracts.


def action_paths(action: ProposedAction) -> tuple[str, ...]:
    """The paths an action touches: the declared ones, then those in its command."""
    return touched_paths(action.paths, action.command)


def action_matches(
    action: ProposedAction,
    *,
    tools: tuple[str, ...] = (),
    command_patterns: tuple[str, ...] = (),
    path_globs: tuple[str, ...] = (),
    outside_workspace: bool = False,
    secret_patterns: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """What an action rule finds in ``action``, as short descriptions, in a fixed order
    (see ``core.action_match.match_action``)."""
    return match_action(
        tool=action.tool,
        command=action.command,
        paths=action.paths,
        content=action.content,
        cwd=action.cwd,
        workspace=action.workspace,
        tools=tools,
        command_patterns=command_patterns,
        path_globs=path_globs,
        outside_workspace=outside_workspace,
        secret_patterns=secret_patterns,
    )
