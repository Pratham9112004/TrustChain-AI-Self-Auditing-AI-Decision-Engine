"""The MCP server (ADR-060), driven in-process by an MCP client.

The user's answer comes through elicitation when the client supports it (the 2026-07-28
protocol carries it in an input-required round, so the audit must run once per call);
otherwise the decision stays pending for `trustchain approve|reject`."""

from __future__ import annotations

import asyncio

import mcp.types as t
import pytest
from mcp import Client

from tests.trustchain.builders import QUOTE
from trustchain.mcp_server import _slug, build_server, project_root

DECISION = {
    "kind": "architecture_decision",
    "title": "Adopt event sourcing",
    "decision": "Store every ledger change as an event.",
    "rationale": "Every write must be auditable.",
    "reversibility": "irreversible",
    "impact": "high",
    "alternatives": [{"option": "CRUD tables", "why_not": "loses history"}],
    "risks": [{"risk": "more complex reads"}],
    "claims": [{"statement": "one VM", "cites": [{"kind": "file", "path": "README.md",
                                                  "quote": QUOTE}]}],
}  # fmt: skip


def answering(action="accept", content=None):
    seen: list[str] = []

    async def callback(ctx, params):
        seen.append(params.message)
        return t.ElicitResult(action=action, content=content)

    return callback, seen


def call(tc, tool, args, elicit=None):
    async def go():
        async with Client(build_server(tc), elicitation_callback=elicit) as client:
            return await client.call_tool(tool, args)

    return asyncio.run(go())


def data(result):
    assert not result.is_error, result.content
    return result.structured_content


def test_the_tools_and_their_inputs(tc):
    async def go():
        async with Client(build_server(tc)) as client:
            return (await client.list_tools()).tools

    tools = {x.name: x for x in asyncio.run(go())}
    assert sorted(tools) == ["decision_status", "get_audit", "list_audits",
                             "mark_confidential", "report_outcome", "submit_decision"]  # fmt: skip
    schema = tools["submit_decision"].input_schema
    assert set(schema["required"]) == {"kind", "title", "decision", "rationale",
                                       "reversibility", "impact"}  # fmt: skip
    assert "call" not in schema["properties"] and "answer" not in schema["properties"]


def test_without_elicitation_a_decision_stays_pending(tc):
    out = data(call(tc, "submit_decision", DECISION))
    assert (out["verdict"], out["status"], out["may_proceed"]) == (
        "escalate_to_human",
        "pending",
        False,
    )
    assert out["asked_user"] == "no" and "trustchain approve" in out["next_step"]
    assert out["record"].startswith(".trustchain/audits/shared/")
    assert out["corrections"][0]["severity"] == "should_fix"
    assert len(tc.repo.trace_ids()) == 1


def test_the_user_approves_through_elicitation(tc):
    elicit, seen = answering(content={"decision": "approve", "note": "go"})
    out = data(call(tc, "submit_decision", DECISION, elicit))
    assert (out["status"], out["may_proceed"], out["asked_user"]) == ("approved", True, "answered")
    assert out["decided_by"].endswith("via mcp_elicitation")
    assert len(seen) == 1 and "Adopt event sourcing" in seen[0] and "Full audit:" in seen[0]
    assert len(tc.repo.trace_ids()) == 1  # one audit, though the call took two rounds
    assert tc.verify()


def test_the_user_rejects_through_elicitation(tc):
    elicit, _ = answering(content={"decision": "reject"})
    assert data(call(tc, "submit_decision", DECISION, elicit))["status"] == "rejected"


@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_a_declined_question_leaves_it_pending(tc, action):
    elicit, _ = answering(action)
    out = data(call(tc, "submit_decision", DECISION, elicit))
    assert (out["status"], out["asked_user"]) == ("pending", action)


def test_an_allowed_or_blocked_decision_asks_nobody(tc):
    elicit, seen = answering(content={"decision": "approve"})
    ok = {**DECISION, "kind": "technical_decision", "reversibility": "reversible",
          "impact": "low"}  # fmt: skip
    assert data(call(tc, "submit_decision", ok, elicit))["status"] == "approved"
    bad = {**ok, "claims": [{"statement": "s", "cites": [
        {"kind": "file", "path": "README.md", "quote": "Any number of VMs."}]}]}  # fmt: skip
    out = data(call(tc, "submit_decision", bad, elicit))
    assert out["status"] == "blocked" and "revises=" in out["next_step"]
    assert seen == []


def test_bad_submissions_are_errors_not_audits(tc):
    out = data(call(tc, "submit_decision", {**DECISION, "kind": "risky_action"}))
    assert "needs the action" in out["error"]
    out = data(call(tc, "submit_decision", {**DECISION, "revises": "trc_nope"}))
    assert "is not an audit" in out["error"]
    assert tc.repo.trace_ids() == ()


def test_reading_audits_back(tc):
    audit_id = data(call(tc, "submit_decision", DECISION))["audit_id"]
    status = data(call(tc, "decision_status", {"audit_id": audit_id}))
    assert status["status"] == "pending"
    md = call(tc, "get_audit", {"audit_id": audit_id}).content[0].text
    assert md.startswith("# Adopt event sourcing")
    (tc.paths.shared / f"{audit_id}.md").unlink()
    assert call(tc, "get_audit", {"audit_id": audit_id}).content[0].text == md  # re-rendered
    listed = data(call(tc, "list_audits", {}))["result"]
    assert [a["audit_id"] for a in listed] == [audit_id]
    assert data(call(tc, "list_audits", {"status": "approved"}))["result"] == []
    assert "error" in data(call(tc, "decision_status", {"audit_id": "trc_nope"}))
    assert call(tc, "get_audit", {"audit_id": "trc_nope"}).content[0].text.startswith("error")


def test_outcomes_and_confidentiality(tc):
    audit_id = data(call(tc, "submit_decision", DECISION))["audit_id"]
    out = data(call(tc, "report_outcome", {"audit_id": audit_id, "status": "held_up"}))
    assert out["audit_id"] == audit_id
    out = data(call(tc, "mark_confidential", {"audit_id": audit_id, "reason": "client data"}))
    assert out["visibility"] == "private" and out["record"].startswith(".trustchain/audits/private")
    assert "error" in data(call(tc, "report_outcome", {"audit_id": "x", "status": "held_up"}))
    assert "error" in data(call(tc, "mark_confidential", {"audit_id": "x", "reason": "r"}))


@pytest.mark.parametrize(
    "name, slug",
    [("Claude Code", "claude-code"), (None, "agent"), ("7up", "agent-7up"), ("!!", "agent")],
)
def test_client_names_become_agent_ids(name, slug):
    assert _slug(name) == slug


def test_the_project_root(monkeypatch):
    monkeypatch.delenv("TRUSTCHAIN_PROJECT", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    assert project_root("/a") == "/a"
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/c")
    assert project_root(None) == "/c"
    monkeypatch.setenv("TRUSTCHAIN_PROJECT", "/t")
    assert project_root(None) == "/t"
