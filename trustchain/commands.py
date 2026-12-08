"""Shell commands and tool calls: how captured commands are matched, which outputs the
agent could have written itself (ADR-066), and the fingerprint of a concrete tool call
(ADR-065). Standard library only (hooks import it).

A hook captures what a command printed. That output did not pass through the agent, but
the agent chose the command, and some commands print whatever the agent puts in them:
``echo "5 passed"``, a heredoc, ``python -c "print('ok')"``. Output of a command that
contains such a printer anywhere stays self-reported, even when captured.

This is a deny-list, so it has the usual hole: an agent can write a script that prints a
fake result and then run it. The record names the exact command, so a person reading it
can see what produced the evidence.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence

from core.action_match import normalize_path, windows_paths

_PRINTERS = (
    r"echo|printf|print|write-output|write-host|write-information|out-host|say|"
    r"set-content|add-content|out-file"
)
#: A printer at the start of the command or of any segment (after ; & | ( newline ` {
#: or a command substitution), optionally after VAR=value assignments.
_PRINTER_RE = re.compile(
    rf"(?i)(?:^|[;&|(\n`{{]|\$\()\s*(?:[A-Za-z_]\w*=\S*\s+)*(?:{_PRINTERS})(?:\.exe)?(?=\s|$|[;&|)])"
)
_HEREDOC_RE = re.compile(r"<<-?\s*['\"]?\w+|<<<")
#: An interpreter given inline code: its own options, then -c / -e / -Command ... (not
#: after ``-m module``, so ``python -m pytest -c pytest.ini`` is a real test run).
_INLINE_CODE_RE = re.compile(
    r"(?i)\b(?:python[0-9.]*|py|node|deno|bun|perl|ruby|php|pwsh|powershell|cmd|sh|bash|zsh)"
    r"(?:\.exe)?(?:\s+-(?!m\b)[A-Za-z0-9][\w.-]*(?:\s+(?![-/])[^\s|;&]+)?)*?"
    r"\s+(?:-[A-Za-z]*c|/c|-e|-r|--eval|-command|-encodedcommand)(?=\s|$)"
)


def normalize_command(command: str) -> str:
    """The command with runs of whitespace collapsed (how captures are looked up)."""
    return " ".join(command.split())


def prints_literals(command: str) -> bool:
    """Whether the command may print text the agent wrote into it (see the module doc)."""
    return bool(
        _PRINTER_RE.search(command)
        or _HEREDOC_RE.search(command)
        or _INLINE_CODE_RE.search(command)
    )


def action_key(
    tool: str,
    command: str | None,
    paths: Sequence[str],
    content: str | None,
    base: str,
) -> str:
    """A fingerprint of a concrete tool call: the tool, the command (whitespace
    collapsed), the paths it touches (made absolute against ``base`` and normalised) and
    a hash of what it writes. A person's approval of an audit covers exactly one call
    with this fingerprint (ADR-065)."""
    windows = windows_paths(base, *paths)
    norm = sorted(normalize_path(p, base, windows) or p for p in paths)
    data = [
        tool.lower(),
        normalize_command(command) if command else None,
        norm,
        hashlib.sha256(content.encode("utf-8")).hexdigest() if content is not None else None,
    ]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()
