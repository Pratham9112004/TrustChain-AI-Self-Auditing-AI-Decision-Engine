"""``trustchain-mcp``: the TrustChain MCP server for any MCP-capable agent (ADR-060).

Tools:

- ``submit_decision``: audit a decision or a risky action; returns the verdict, the
  status, corrections and the path of the readable record. When a person must decide
  and the client supports MCP elicitation, the server asks the *user* right away;
  otherwise the decision stays pending until ``trustchain approve|reject`` is run in a
  terminal;
- ``decision_status``, ``get_audit``, ``list_audits``: read audits back;
- ``report_outcome``: what happened to a decision later;
- ``mark_confidential``: make a record private (an agent can never make one shared).

The project is ``--project DIR``, else ``$TRUSTCHAIN_PROJECT``, else
``$CLAUDE_PROJECT_DIR``, else the working directory.
"""

import argparse
import hashlib
import os
import re
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from mcp.server.elicitation import ElicitationResult
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.resolve import Elicit, Resolve
from pydantic import BaseModel, Field

from core.contracts import (
    ApprovalChannel,
    HumanChoice,
    OutcomeReporter,
    OutcomeStatus,
    Visibility,
    VisibilityActor,
)
from trustchain.records import AuditState, Status
from trustchain.service import TrustChain, TrustChainError, may_proceed, verdict_line
from trustchain.submission import (
    ActionInput,
    Alternative,
    ClaimInput,
    DecisionKind,
    Impact,
    Reversibility,
    Risk,
    Submission,
)

INSTRUCTIONS = """\
TrustChain audits your important decisions before they take effect. Submit every \
architecture, technical or project decision, and every risky action (deleting files, \
force-pushing, writing secrets or outside the project), with submit_decision BEFORE \
acting on it. Cite project files with exact quotes: only quotes the auditor finds in \
the file count as evidence. Act only when the result says may_proceed is true. If the \
decision is BLOCKED, apply the corrections and resubmit with `revises` set to the \
audit ID. If it is pending, a person decides: tell the user, and check \
decision_status later. Never run `trustchain approve` or `reject` yourself."""


MEMO_SECONDS = 600


@dataclass(frozen=True)
class Submitted:
    """One submit_decision call's audit (or why there is none)."""

    state: AuditState | None
    notes: tuple[str, ...]
    error: str | None
    client: str | None


class Approval(BaseModel):
    """The user's answer to an escalated decision."""

    decision: Literal["approve", "reject"] = Field(description="Approve or reject it.")
    note: str = Field(default="", description="Optional: why.")


def _slug(name: str | None) -> str:
    s = re.sub(r"[^a-z0-9_.:-]+", "-", (name or "").lower()).strip("-.:")
    if not s:
        return "agent"
    return s[:64] if s[:1].isalpha() else f"agent-{s}"[:64]


def summary(state: AuditState) -> dict[str, Any]:
    t = state.trace
    return {
        "audit_id": state.audit_id,
        "title": state.title,
        "kind": t.proposal.task.kind,
        "verdict": t.verdict.code.value,
        "status": state.status.value,
        "may_proceed": may_proceed(state),
        "decided_by": state.decided_by,
        "visibility": state.visibility.value,
        "superseded_by": state.superseded_by,
        "submitted_at": t.proposal.submitted_at.isoformat(),
    }


def build_server(tc: TrustChain) -> MCPServer:
    server = MCPServer("trustchain", instructions=INSTRUCTIONS)
    lock = threading.Lock()

    def record_path(state: AuditState) -> str:
        folder = tc.paths.folder(state.visibility)
        return (folder / f"{state.audit_id}.md").relative_to(tc.paths.root).as_posix()

    def result(state: AuditState, **extra: Any) -> dict[str, Any]:
        out = summary(state)
        out["message"] = verdict_line(state)
        out["record"] = record_path(state)
        if state.trace.summary is not None:
            out["explanation"] = state.trace.summary.text
        out["corrections"] = [
            {"severity": c.severity.value, "instruction": c.instruction, "finding": c.finding,
             "subject": c.subject}
            for c in tc.corrections(state.trace)
        ]  # fmt: skip
        out.update(extra)
        return out

    memo: dict[str, tuple[float, Submitted]] = {}

    def audited(  # resolver: runs before the tool body (and again on each retry round)
        kind: DecisionKind,
        title: str,
        decision: str,
        rationale: str,
        reversibility: Reversibility,
        impact: Impact,
        alternatives: list[Alternative] | None,
        risks: list[Risk] | None,
        claims: list[ClaimInput] | None,
        action: ActionInput | None,
        confidential: bool,
        revises: str | None,
        ctx: Context,
    ) -> Submitted:
        """Audit the submission once: a retry round of the same call reuses the audit."""
        params = ctx.request_context.session.client_params
        client = params.client_info.name if params is not None else None
        try:
            sub = Submission(
                kind=kind, title=title, decision=decision, rationale=rationale,
                reversibility=reversibility, impact=impact, alternatives=tuple(alternatives or ()),
                risks=tuple(risks or ()), claims=tuple(claims or ()), action=action,
                confidential=confidential, revises=revises,
            )  # fmt: skip
        except ValueError as exc:
            return Submitted(None, (), f"invalid submission: {exc}", client)
        key = hashlib.sha256(f"{client}|{sub.model_dump_json()}".encode()).hexdigest()
        now = time.monotonic()
        with lock:
            for k in [k for k, (at, _) in memo.items() if now - at > MEMO_SECONDS]:
                del memo[k]
            if key in memo:
                done = memo[key][1]
                state = tc.state(done.state.audit_id) if done.state is not None else None
                return Submitted(state, done.notes, done.error, client)
            try:
                res = tc.submit(sub, agent_id=_slug(client))
            except TrustChainError as exc:
                return Submitted(None, (), str(exc), client)
            memo[key] = (now, Submitted(res.state, res.notes, None, client))
            return memo[key][1]

    def ask(call: Annotated[Submitted, Resolve(audited)], ctx: Context) -> Elicit[Approval] | None:
        """Ask the user to approve or reject a pending decision, if the client can."""
        if call.state is None or call.state.status is not Status.PENDING:
            return None
        caps = ctx.client_capabilities
        form = caps.elicitation if caps is not None else None
        if form is None or (form.form is None and form.url is not None):
            return None
        return Elicit(_question(call.state, tc), Approval)

    @server.tool()
    def submit_decision(
        kind: DecisionKind,
        title: str,
        decision: str,
        rationale: str,
        reversibility: Reversibility,
        impact: Impact,
        call: Annotated[Submitted, Resolve(audited)],
        answer: Annotated[ElicitationResult[Approval], Resolve(ask)],
        alternatives: list[Alternative] | None = None,
        risks: list[Risk] | None = None,
        claims: list[ClaimInput] | None = None,
        action: ActionInput | None = None,
        confidential: bool = False,
        revises: str | None = None,
    ) -> dict[str, Any]:
        """Audit a decision (or a risky action) before acting on it.

        kind: architecture_decision | technical_decision | project_decision | risky_action.
        claims: what the decision rests on; cite project files with verbatim quotes
        ({"kind": "file", "path": "docs/x.md", "quote": "..."}). A command you ran may be
        cited as {"kind": "command", "command": "pytest -q"}: if a hook captured its output,
        the auditor reads that. Web pages and user statements may be cited too, but they
        are self-reported and never verify a claim on their own.
        action: for risky_action, the tool call ({"tool": "Bash", "command": "..."}).
        revises: the audit ID this resubmission fixes."""
        if call.state is None:
            return {"error": call.error or "the submission could not be audited"}
        state = call.state
        asked = "no"
        data = getattr(answer, "data", None)
        if isinstance(data, Approval):
            with lock:
                state = tc.state(state.audit_id)
                if state.status is Status.PENDING:
                    state = tc.decide(
                        state.audit_id,
                        HumanChoice(data.decision),
                        channel=ApprovalChannel.MCP_ELICITATION,
                        actor=f"user via {call.client or 'the MCP client'}",
                        note=data.note.strip() or None,
                    )
            asked = "answered"
        elif answer.action != "accept":
            asked = answer.action  # the user declined or cancelled: still pending
        extra: dict[str, Any] = {"notes": list(call.notes), "asked_user": asked}
        if state.status is Status.PENDING:
            extra["next_step"] = (
                "A person must decide. Tell the user to run `trustchain approve "
                f"{state.audit_id}` or `trustchain reject {state.audit_id}` in a terminal, "
                "then check decision_status. Do not act on it until then."
            )
        elif state.status is Status.BLOCKED:
            extra["next_step"] = (
                "Apply the corrections, then resubmit with revises="
                f"{state.audit_id!r}. Do not act on this decision."
            )
        return result(state, **extra)

    @server.tool()
    def decision_status(audit_id: str) -> dict[str, Any]:
        """The current status of an audit: approved, pending, rejected, blocked, superseded."""
        try:
            with lock:
                return result(tc.state(audit_id))
        except TrustChainError as exc:
            return {"error": str(exc)}

    @server.tool()
    def get_audit(audit_id: str) -> str:
        """The full readable audit record (Markdown)."""
        try:
            with lock:
                state = tc.state(audit_id)
                path = tc.paths.root / record_path(state)
                if not path.exists():
                    tc.render(state)
                return path.read_text(encoding="utf-8")
        except TrustChainError as exc:
            return f"error: {exc}"

    @server.tool()
    def list_audits(status: Status | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """This project's audits, newest first (optionally only those with one status)."""
        with lock:
            states = tc.states()
        states.sort(key=lambda s: (s.trace.proposal.submitted_at, s.audit_id), reverse=True)
        return [summary(s) for s in states if status is None or s.status is status][:limit]

    @server.tool()
    def report_outcome(
        audit_id: str, status: OutcomeStatus, note: str | None = None
    ) -> dict[str, Any]:
        """Report what happened to a decision later: held_up, reverted, failed, overruled,
        other. It is recorded on the audit; only a person's report (`trustchain outcome`)
        is learned from."""
        try:
            with lock:
                receipt = tc.report_outcome(
                    audit_id, status, reported_by=OutcomeReporter.AGENT, note=note
                )
                return result(receipt.state, learning=receipt.why)
        except TrustChainError as exc:
            return {"error": str(exc)}

    @server.tool()
    def mark_confidential(audit_id: str, reason: str) -> dict[str, Any]:
        """Move an audit's record to the private folder (never committed). Only a person
        can share a record again."""
        try:
            with lock:
                state = tc.set_visibility(audit_id, Visibility.PRIVATE,
                                          actor=VisibilityActor.AGENT, reason=reason)  # fmt: skip
                return result(state)
        except TrustChainError as exc:
            return {"error": str(exc)}

    return server


def _question(state: AuditState, tc: TrustChain) -> str:
    t = state.trace
    lines = [f"TrustChain: {state.title}", verdict_line(state), ""]
    lines.append(f"Decision: {t.proposal.context.get('decision', '')}"[:1500])
    if t.summary is not None:
        lines += ["", t.summary.text[:1500]]
    corrections = tc.corrections(t)
    if corrections:
        lines += ["", "Findings:"]
        lines += [f"- {c.severity.value}: {c.instruction[:300]}" for c in corrections[:8]]
    where = (tc.paths.folder(state.visibility) / f"{state.audit_id}.md").as_posix()
    lines += ["", f"Full audit: {where}"]
    return "\n".join(lines)


def project_root(arg: str | None) -> str:
    for candidate in (arg, os.environ.get("TRUSTCHAIN_PROJECT"),
                      os.environ.get("CLAUDE_PROJECT_DIR")):  # fmt: skip
        if candidate:
            return candidate
    return os.getcwd()


def main(argv: Sequence[str] | None = None) -> None:  # pragma: no cover - runs a server
    parser = argparse.ArgumentParser(prog="trustchain-mcp", description=__doc__.splitlines()[0])
    parser.add_argument("--project", help="the project directory (default: see the docs)")
    args = parser.parse_args(argv)
    tc = TrustChain(project_root(args.project))
    try:
        build_server(tc).run("stdio")
    finally:
        tc.close()


if __name__ == "__main__":  # pragma: no cover
    main()
