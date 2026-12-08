"""How action rules match a tool call: pure string work on the standard library alone.

``core.contracts.action`` wraps these functions for a ``ProposedAction``; a hook that must
decide in milliseconds whether a tool call needs an audit at all (ADR-063) calls them
directly, without loading the contracts. There is one implementation, so the hook's quick
check and the trace's recomputed findings can never disagree.

No filesystem access and no shell. Two consequences, both deliberate:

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
from collections.abc import Sequence
from fnmatch import fnmatchcase

_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def windows_paths(*paths: str | None) -> bool:
    """Whether any of the paths is a Windows path (a drive letter or a UNC share)."""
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


def touched_paths(paths: Sequence[str], command: str | None) -> tuple[str, ...]:
    """The paths an action touches: the declared ones, then those in its command."""
    found = (*paths, *(command_paths(command) if command else ()))
    return tuple(dict.fromkeys(found))


def tool_matches(patterns: Sequence[str], tool: str) -> bool:
    """Glob patterns, case-insensitive; no patterns means every tool."""
    return not patterns or any(fnmatchcase(tool.lower(), p.lower()) for p in patterns)


_COMPILED: dict[str, re.Pattern[str]] = {}


def _regex(pattern: str) -> re.Pattern[str]:
    if pattern not in _COMPILED:
        _COMPILED[pattern] = re.compile(pattern)
    return _COMPILED[pattern]


def match_action(
    *,
    tool: str,
    command: str | None,
    paths: Sequence[str],
    content: str | None,
    cwd: str | None,
    workspace: str | None,
    tools: Sequence[str] = (),
    command_patterns: Sequence[str] = (),
    path_globs: Sequence[str] = (),
    outside_workspace: bool = False,
    secret_patterns: Sequence[str] = (),
) -> tuple[str, ...]:
    """What an action rule finds in a tool call, as short descriptions, in a fixed order.

    Empty if the rule's tools don't cover the tool, or nothing matches. Secret findings
    name the pattern's position, never the matched text, so a finding can be shown
    without leaking the secret.
    """
    if not tool_matches(tools, tool):
        return ()
    found: list[str] = []
    if command is not None:
        found += [f"command matches {p!r}" for p in command_patterns if _regex(p).search(command)]
    windows = windows_paths(workspace, cwd, *paths)
    root = normalize_path(workspace, None, windows) if workspace else None
    for raw in touched_paths(paths, command):
        norm = normalize_path(raw, cwd, windows)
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
    texts = [t for t in (command, content) if t]
    for i, p in enumerate(secret_patterns, start=1):
        if any(_regex(p).search(t) for t in texts):
            found.append(f"text matches secret pattern #{i}")
    return tuple(dict.fromkeys(found))
