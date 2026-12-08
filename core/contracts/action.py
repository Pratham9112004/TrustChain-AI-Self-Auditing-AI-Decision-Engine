"""ProposedAction: a concrete thing the agent wants to *do*, and how action rules match it.

A decision such as "use Postgres" changes nothing by itself; an action does: run this
shell command, write this file. A proposal may carry one ``ProposedAction``. Action rules
(``kind: action`` in a policy pack, ADR-053) match it by tool name, command text, the
paths it touches, whether a path leaves the workspace, and secrets in what it writes.

The matching here is pure string work (no filesystem access, no shell), so the trace can
recompute every action finding from the proposal alone. Two consequences, both
deliberate:

- Paths are normalised lexically. A symlink inside the workspace that points outside it
  is not caught here; the integration that executes the action must not follow it.
- Paths inside a shell command are found heuristically (path-like tokens). The command
  patterns of a rule are the primary check for shell commands; the path checks are a
  second net.
"""

from __future__ import annotations

import ntpath
import posixpath
import re
import shlex
from fnmatch import fnmatchcase
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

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


# ---------------------------------------------------------------------- paths


_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _windows(*paths: str | None) -> bool:
    return any(p and (_DRIVE_RE.match(p) or p.startswith("\\\\")) for p in paths)


def _is_absolute(path: str, windows: bool) -> bool:
    return (
        bool(_DRIVE_RE.match(path) or path.startswith(("\\\\", "/", "\\")))
        if windows
        else (path.startswith("/"))
    )


def normalize_path(path: str, cwd: str | None, windows: bool) -> str | None:
    """``path`` made absolute against ``cwd`` and normalised lexically, with ``/`` as the
    separator. None if it can't be placed: a home-relative or variable path (``~``,
    ``$HOME``), or a relative path with no ``cwd``."""
    if path.startswith(("~", "$", "%")):
        return None
    if not _is_absolute(path, windows):
        if cwd is None:
            return None
        path = (ntpath if windows else posixpath).join(cwd, path)
    out = ntpath.normpath(path).replace("\\", "/") if windows else posixpath.normpath(path)
    return out.lower() if windows else out  # Windows paths are case-insensitive


def _inside(path: str, root: str) -> bool:
    root = root.rstrip("/")
    return path == root or path.startswith(root + "/")


def _relative(path: str, root: str) -> str:
    return path[len(root.rstrip("/")) + 1 :] if path != root.rstrip("/") else "."


#: Tokens of a shell command that look like paths. URLs and options are left out.
_PATH_TOKEN_RE = re.compile(r"^(?:/|~|\.{1,2}(?:/|\\|$)|[A-Za-z]:[\\/]|\\\\|\$HOME|%USERPROFILE%)")


def command_paths(command: str) -> tuple[str, ...]:
    """Path-like tokens of a shell command (heuristic; see the module docstring)."""
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        tokens = command.split()
    out: list[str] = []
    for token in tokens:
        if token.startswith("-") and "=" in token:
            token = token.split("=", 1)[1]
        if "://" in token or token.startswith("-"):
            continue
        if _PATH_TOKEN_RE.match(token):
            out.append(token)
    return tuple(dict.fromkeys(out))


def action_paths(action: ProposedAction) -> tuple[str, ...]:
    """The paths an action touches: the declared ones, then those in its command."""
    found = (*action.paths, *(command_paths(action.command) if action.command else ()))
    return tuple(dict.fromkeys(found))


# ---------------------------------------------------------------------- matching


def tool_matches(patterns: tuple[str, ...], tool: str) -> bool:
    """Glob patterns, case-insensitive; no patterns means every tool."""
    return not patterns or any(fnmatchcase(tool.lower(), p.lower()) for p in patterns)


def _regex(pattern: str) -> re.Pattern[str]:
    if pattern not in _COMPILED:
        _COMPILED[pattern] = re.compile(pattern)
    return _COMPILED[pattern]


_COMPILED: dict[str, re.Pattern[str]] = {}


def action_matches(
    action: ProposedAction,
    *,
    tools: tuple[str, ...] = (),
    command_patterns: tuple[str, ...] = (),
    path_globs: tuple[str, ...] = (),
    outside_workspace: bool = False,
    secret_patterns: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """What an action rule finds in ``action``, as short descriptions, in a fixed order.

    Empty if the rule's tools don't cover the action's tool, or nothing matches. Secret
    findings name the pattern's position, never the matched text, so a finding can be
    shown without leaking the secret.
    """
    if not tool_matches(tools, action.tool):
        return ()
    found: list[str] = []
    if action.command is not None:
        found += [
            f"command matches {p!r}" for p in command_patterns if _regex(p).search(action.command)
        ]
    windows = _windows(action.workspace, action.cwd, *action.paths)
    root = normalize_path(action.workspace, None, windows) if action.workspace else None
    for raw in action_paths(action):
        norm = normalize_path(raw, action.cwd, windows)
        names = [raw.replace("\\", "/")]
        if norm is not None and root is not None and _inside(norm, root):
            names.append(_relative(norm, root))
        if norm is not None:
            names.append(norm)
        for glob in path_globs:
            pattern = glob.lower() if windows else glob
            if any(fnmatchcase(n.lower() if windows else n, pattern) for n in names):
                found.append(f"path {raw!r} matches {glob!r}")
        if outside_workspace and (norm is None or root is None or not _inside(norm, root)):
            why = "cannot be placed inside" if norm is None or root is None else "is outside"
            found.append(f"path {raw!r} {why} the workspace")
    texts = [t for t in (action.command, action.content) if t]
    for i, p in enumerate(secret_patterns, start=1):
        if any(_regex(p).search(t) for t in texts):
            found.append(f"text matches secret pattern #{i}")
    return tuple(dict.fromkeys(found))
