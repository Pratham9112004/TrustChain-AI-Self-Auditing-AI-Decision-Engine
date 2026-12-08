"""Which tool calls need an audit: the PreToolUse hook's quick check (ADR-063).

Every Bash, PowerShell, Write, Edit, MultiEdit and NotebookEdit call passes through the
hook, so the common case (a call no rule cares about) must cost milliseconds, not the
second it takes to load the contracts. This module therefore uses the standard library
and ``core.action_match`` only:

- ``tool_call`` turns Claude Code's tool input into the action TrustChain audits;
- ``gate_rules`` returns the project's effective action rules from a JSON cache in
  ``.trustchain/cache/``, rebuilt from the real packs (built-in decision pack plus the
  project's ``policy.yaml``) whenever any of those files changes;
- ``flagged`` runs the same matcher the trace uses (one implementation), so the quick
  check and the audit can't disagree about whether a rule fires.

A call no rule matches passes with no audit and no record (the user's choice for Phase
12). A matched call gets a full audit through the service.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.action_match import match_action

GATED_TOOLS = ("Bash", "PowerShell", "Write", "Edit", "MultiEdit", "NotebookEdit")
SHELL_TOOLS = ("Bash", "PowerShell")
STATE_DIR = ".trustchain"
CACHE_FILE = "cache/gate.json"
#: The built-in policy packs, found without importing ``plugins`` (which loads nothing
#: heavy, but this keeps the module self-contained).
BUILT_IN_PACKS = Path(__file__).resolve().parents[2] / "plugins" / "decision_pack" / "policy_packs"
CACHE_FORMAT = 1


@dataclass(frozen=True)
class Call:
    """A tool call as TrustChain audits it."""

    tool: str
    command: str | None
    paths: tuple[str, ...]
    content: str | None
    cwd: str
    description: str | None = None

    def summary(self, limit: int = 80) -> str:
        what = self.command if self.command is not None else ", ".join(self.paths)
        what = " ".join(what.split())
        return what if len(what) <= limit else what[: limit - 3] + "..."


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def tool_call(tool: str, tool_input: dict[str, Any], cwd: str) -> Call | None:
    """The action a gated tool call would take, or None for a tool TrustChain doesn't
    gate (or an input it can't read: the call is then left to Claude Code)."""
    if tool not in GATED_TOOLS:
        return None
    desc = _text(tool_input.get("description"))
    if tool in SHELL_TOOLS:
        command = _text(tool_input.get("command"))
        return Call(tool, command, (), None, cwd, desc) if command else None
    if tool == "NotebookEdit":
        path = _text(tool_input.get("notebook_path"))
        content = tool_input.get("new_source")
    else:
        path = _text(tool_input.get("file_path"))
        if tool == "Write":
            content = tool_input.get("content")
        elif tool == "Edit":
            content = tool_input.get("new_string")
        else:  # MultiEdit
            edits = tool_input.get("edits")
            parts = (
                [e.get("new_string") for e in edits if isinstance(e, dict)]
                if isinstance(edits, list)
                else []
            )
            content = "\n".join(p for p in parts if isinstance(p, str))
    if path is None:
        return None
    return Call(tool, None, (path,), content if isinstance(content, str) else None, cwd, desc)


# ---------------------------------------------------------------------- the rule cache


def _stamp(path: Path) -> list[Any]:
    try:
        st = path.stat()
    except OSError:
        return [path.name, None]
    return [path.name, st.st_mtime_ns, st.st_size]


def cache_key(root: Path) -> str:
    """Changes whenever the project's policy file or a built-in pack file changes."""
    files = [root / STATE_DIR / "policy.yaml", *sorted(BUILT_IN_PACKS.glob("*.yaml"))]
    data = [CACHE_FORMAT, str(BUILT_IN_PACKS), *(_stamp(f) for f in files)]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def build_rules(root: Path) -> list[dict[str, Any]]:
    """The project's effective action rules, from the real packs (the slow path)."""
    from core.contracts import ActionRule
    from trustchain.config import Packs, load_policy

    packs = Packs(load_policy(root / STATE_DIR / "policy.yaml"))
    pack = packs.policies.for_task("risky_action")
    rules = []
    for rule in pack.rules if pack is not None else ():
        if isinstance(rule, ActionRule):
            rules.append(
                {
                    "id": rule.id,
                    "on_fail": rule.on_fail.value,
                    "tools": list(rule.tools),
                    "command_patterns": list(rule.command_patterns),
                    "path_globs": list(rule.path_globs),
                    "outside_workspace": rule.outside_workspace,
                    "secret_patterns": list(rule.secret_patterns),
                }
            )
    return rules


def gate_rules(root: Path) -> list[dict[str, Any]]:
    """The project's action rules, from the cache when it is current."""
    key = cache_key(root)
    path = root / STATE_DIR / CACHE_FILE
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("key") == key and isinstance(cached.get("rules"), list):
            return cached["rules"]
    except (OSError, ValueError, AttributeError):
        pass
    rules = build_rules(root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"key": key, "rules": rules}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:  # pragma: no cover - a read-only project still gets checked
        pass
    return rules


def flagged(call: Call, rules: list[dict[str, Any]], workspace: str) -> list[tuple[str, str]]:
    """(rule ID, finding) for every action rule the call trips."""
    found: list[tuple[str, str]] = []
    for rule in rules:
        for finding in match_action(
            tool=call.tool,
            command=call.command,
            paths=call.paths,
            content=call.content,
            cwd=call.cwd,
            workspace=workspace,
            tools=rule["tools"],
            command_patterns=rule["command_patterns"],
            path_globs=rule["path_globs"],
            outside_workspace=rule["outside_workspace"],
            secret_patterns=rule["secret_patterns"],
        ):
            found.append((rule["id"], finding))
    return found
