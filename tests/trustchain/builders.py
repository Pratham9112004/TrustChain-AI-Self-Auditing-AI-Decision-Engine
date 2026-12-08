"""A small project on disk and submissions against it, for the product-layer tests."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from trustchain.service import TrustChain
from trustchain.submission import Submission

T0 = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)

README = """\
# Ledger service

The service must run on a single small VM.
Budget: 50 EUR per month.
All data must stay in the EU.
"""
PYPROJECT = """\
[project]
name = "ledger"
requires-python = ">=3.11"
license = "MIT"
"""
REQUIREMENTS = """\
# Requirements

R1. Every write must be auditable.
R2. Downtime of a few minutes is acceptable.
"""


def clock():
    ticks = itertools.count()
    return lambda: T0 + timedelta(seconds=next(ticks))


def make_project(root: Path, **files: str) -> Path:
    contents = {"README.md": README, "pyproject.toml": PYPROJECT,
                "docs/requirements.md": REQUIREMENTS, **files}  # fmt: skip
    for rel, text in contents.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def open_project(root: Path, **kw: Any) -> TrustChain:
    return TrustChain(root, clock=clock(), **kw)


QUOTE = "The service must run on a single small VM."


def decision(**overrides: Any) -> Submission:
    data: dict[str, Any] = {
        "kind": "technical_decision",
        "title": "Use SQLite for the ledger",
        "decision": "Store the ledger in SQLite.",
        "rationale": "The service runs on one small VM; a database server is not needed.",
        "alternatives": [{"option": "PostgreSQL", "why_not": "needs a server to run"}],
        "risks": [{"risk": "write contention", "mitigation": "WAL mode"}],
        "reversibility": "reversible",
        "impact": "medium",
        "claims": [
            {
                "statement": "The service runs on one VM.",
                "cites": [{"kind": "file", "path": "README.md", "quote": QUOTE}],
            }
        ],
    }
    data.update(overrides)
    return Submission.model_validate(data)


def action(command: str, **overrides: Any) -> Submission:
    data: dict[str, Any] = {
        "kind": "risky_action",
        "title": f"Run {command[:40]}",
        "decision": f"Run `{command}`.",
        "rationale": "Part of the task.",
        "reversibility": "costly",
        "impact": "medium",
        "action": {"tool": "Bash", "command": command},
    }
    data.update(overrides)
    return Submission.model_validate(data)
