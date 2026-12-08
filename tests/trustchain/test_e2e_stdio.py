"""End to end: the real ``trustchain-mcp`` process over stdio, then the CLI, in a scratch
project.

A grounded decision is auto-approved; a decision quoting the README falsely is BLOCKED
with corrections; an irreversible one is ESCALATED and stays pending until
``trustchain approve`` (run as a person, at a terminal) resolves it. Afterwards the log
verifies, every audit has its .md and .json, and each appears in INDEX.md and in
``trustchain audits list``.
"""

from __future__ import annotations

import asyncio
import os
import sys

from mcp import Client, StdioServerParameters

from cli.main import main as cli
from tests.trustchain.builders import QUOTE, make_project

BASE = {
    "kind": "architecture_decision",
    "rationale": "The README says one small VM.",
    "alternatives": [{"option": "PostgreSQL", "why_not": "needs a server"}],
    "risks": [{"risk": "write contention"}],
    "reversibility": "reversible",
    "impact": "medium",
}


def cite(quote):
    return [{"statement": "s", "cites": [{"kind": "file", "path": "README.md", "quote": quote}]}]


def test_mcp_over_stdio_then_the_cli(tmp_path, capsys):
    project = make_project(tmp_path / "scratch")
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "trustchain.mcp_server", "--project", str(project)],
        env=env,
    )

    async def session():
        async with Client(params) as client:
            calls = [
                {**BASE, "title": "Use SQLite", "decision": "Use SQLite.", "claims": cite(QUOTE)},
                {**BASE, "title": "Use Kubernetes", "decision": "Use a cluster.",
                 "claims": cite("The service may run on many VMs.")},
                {**BASE, "title": "Event sourcing", "decision": "Make events the record.",
                 "reversibility": "irreversible", "claims": cite(QUOTE)},
            ]  # fmt: skip
            out = []
            for args in calls:
                r = await client.call_tool("submit_decision", args)
                assert not r.is_error, r.content
                out.append(r.structured_content)
            status = await client.call_tool("decision_status", {"audit_id": out[2]["audit_id"]})
            return out, status.structured_content

    (allowed, blocked, escalated), status = asyncio.run(session())
    assert (allowed["verdict"], allowed["status"], allowed["may_proceed"]) == (
        "allow", "approved", True
    )  # fmt: skip
    assert (blocked["verdict"], blocked["status"]) == ("block", "blocked")
    assert blocked["corrections"][0]["severity"] == "must_fix"
    assert "does not contain" in blocked["corrections"][0]["instruction"]
    assert (escalated["verdict"], status["status"]) == ("escalate_to_human", "pending")

    audit_id = escalated["audit_id"]
    p = ["--project", str(project)]
    assert cli(["approve", audit_id, *p], ask=lambda _: audit_id[-6:],
               interactive=lambda: True) == 0  # fmt: skip
    assert cli(["verify", *p]) == 0
    capsys.readouterr()
    assert cli(["audits", "list", *p]) == 0
    listing = capsys.readouterr().out

    index = (project / ".trustchain/audits/shared/INDEX.md").read_text(encoding="utf-8")
    for a in (allowed, blocked, escalated):
        for ext in (".md", ".json"):
            assert (project / ".trustchain/audits/shared" / f"{a['audit_id']}{ext}").exists()
        assert a["audit_id"] in index and a["audit_id"] in listing
    approved = (project / ".trustchain/audits/shared" / f"{audit_id}.md").read_text("utf-8")
    assert "**Status** APPROVED" in approved and "via cli" in approved
