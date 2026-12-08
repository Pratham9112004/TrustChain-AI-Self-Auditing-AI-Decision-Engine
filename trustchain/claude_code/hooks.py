"""Claude Code hook handlers and the ``trustchain-hook`` command (ADR-063 to ADR-068).

    trustchain-hook pre-tool-use | post-tool-use | post-tool-use-failure | stop

Each reads the hook's JSON from stdin and writes at most one JSON object to stdout.

- **pre-tool-use** (synchronous, fails closed). A Bash, PowerShell, Write, Edit,
  MultiEdit or NotebookEdit call no action rule matches passes untouched: no output, so
  Claude Code's own permissions apply. A matched call is audited as an intercepted
  ``risky_action``:

  - BLOCK: ``deny``; the reason (with the corrections) goes to the agent.
  - A person must decide, and Claude Code will surely show its permission prompt to a
    person (permission modes ``default``, ``plan``, ``auto``; ``acceptEdits`` for shell
    commands only): ``ask``, with the audit in the prompt.
  - A person must decide, and no prompt is certain (``bypassPermissions``, ``dontAsk``,
    acceptEdits on a file edit, an unknown mode): ``deny`` and *hold* the audit for
    ``trustchain approve``; the same call, retried after a person approved, is let
    through once.
  - A person already approved this exact call (same fingerprint) and it has not run:
    ``allow``.

- **post-tool-use / post-tool-use-failure** (asynchronous). Records the call as a
  capture (ADR-064): shell output and web results in full (up to a cap), file reads and
  writes by hash. If the call was one TrustChain gated, records that it ran or failed;
  if the user was asked in the permission prompt, the call running means they approved
  it, which is recorded as their decision (``client_prompt``, marked as inferred).

- **stop** (synchronous). A prompted call that never ran (the user said no, or
  interrupted) is recorded as rejected once it is a minute old. Then the detector looks
  for decisions the agent made without submitting them (ADR-068); each gets an audit, and
  the stop is blocked once so the agent submits it properly.

The project is ``$CLAUDE_PROJECT_DIR``, else ``$TRUSTCHAIN_PROJECT``, else the hook's
``cwd``. Exit codes: 0 with the JSON answer; 2 when pre-tool-use cannot check a call
(Claude Code then blocks it: fail closed); 1 for any other failure (non-blocking).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from trustchain.claude_code.gate import SHELL_TOOLS, Call, flagged, gate_rules, tool_call

if TYPE_CHECKING:  # the heavy imports wait until a call needs an audit
    from core.contracts import ToolCapture
    from trustchain.service import TrustChain

ASK_MODES = frozenset({"default", "manual", "plan", "auto"})
ASK_MODES_SHELL_ONLY = frozenset({"acceptEdits"})
OBSERVER = "claude_code.post_tool_use"
CAPTURED_TOOLS = (
    "Bash", "PowerShell", "Write", "Edit", "MultiEdit", "NotebookEdit",
    "Read", "Grep", "Glob", "WebFetch", "WebSearch",
)  # fmt: skip
KEEP_TEXT = ("Bash", "PowerShell", "WebFetch", "WebSearch")
WRITE_FIELDS = ("content", "new_string", "old_string", "new_source", "edits")
AGENT_ID = "claude-code"
NOT_RUN_AFTER_SECONDS = 60
MAX_REASON = 1800

Opener = Callable[[Path], "TrustChain"]


def _open(root: Path) -> TrustChain:
    from trustchain.service import TrustChain

    return TrustChain(root)


def project_root(data: dict[str, Any]) -> Path:
    for candidate in (
        os.environ.get("CLAUDE_PROJECT_DIR"),
        os.environ.get("TRUSTCHAIN_PROJECT"),
        data.get("cwd"),
    ):
        if isinstance(candidate, str) and candidate:
            return Path(candidate).resolve()
    return Path.cwd().resolve()


def can_ask(mode: Any, tool: str) -> bool:
    """Whether Claude Code will surely show its permission prompt to a person."""
    return mode in ASK_MODES or (mode in ASK_MODES_SHELL_ONLY and tool in SHELL_TOOLS)


def _ids(data: dict[str, Any]) -> tuple[str, str]:
    session = str(data.get("session_id") or "unknown-session")[:256]
    call_id = str(data.get("tool_use_id") or "")[:256]
    return session, call_id


def _pre(decision: str, reason: str, system: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason[:MAX_REASON],
        }
    }
    if system:
        out["systemMessage"] = system[:MAX_REASON]
    return out


# ---------------------------------------------------------------------- PreToolUse


def pre_tool_use(data: dict[str, Any], root: Path, open_tc: Opener = _open) -> dict | None:
    tool = str(data.get("tool_name") or "")
    tool_input = data.get("tool_input")
    cwd = str(data.get("cwd") or root)
    call = tool_call(tool, tool_input if isinstance(tool_input, dict) else {}, cwd)
    if call is None:
        return None
    hits = flagged(call, gate_rules(root), str(root))
    if not hits:
        return None
    return _audit_call(call, hits, data, root, open_tc)


def _audit_call(
    call: Call,
    hits: Sequence[tuple[str, str]],
    data: dict[str, Any],
    root: Path,
    open_tc: Opener,
) -> dict[str, Any] | None:
    from core.contracts import ToolCallStage
    from core.contracts.action import MAX_ACTION_TEXT
    from trustchain.commands import action_key
    from trustchain.records import Status
    from trustchain.service import brief

    session, call_id = _ids(data)
    shown = f"`{call.summary()}`"
    too_long = [t for t in (call.command, call.content) if t and len(t) > MAX_ACTION_TEXT]
    if too_long:
        return _pre(
            "deny",
            f"TrustChain must audit this {call.tool} call ({'; '.join(f for _, f in hits)}), "
            f"but it is longer than {MAX_ACTION_TEXT} characters. Split it into smaller "
            "calls.",
        )
    key = action_key(call.tool, call.command, call.paths, call.content, call.cwd)
    with open_tc(root) as tc:
        approved = tc.approved_for(key)
        if approved is not None:
            tc.call_event(approved.audit_id, ToolCallStage.ALLOWED, call_id or "unknown",
                          session=session)  # fmt: skip
            return _pre(
                "allow",
                f"TrustChain: {approved.decided_by} approved this exact call in audit "
                f"{approved.audit_id}.",
            )
        state = next((s for s in tc.action_states(key) if s.status is Status.PENDING), None)
        if state is None:
            state = tc.submit(_submission(call, hits, session, call_id), agent_id=AGENT_ID).state
        text = brief(state, tc)
        if state.status is Status.BLOCKED:
            return _pre(
                "deny",
                f"{text}\n\nDo not retry this call unchanged. Apply the corrections, or "
                f"submit it as a risky_action decision with revises={state.audit_id!r}.",
                f"TrustChain blocked {shown} (audit {state.audit_id}).",
            )
        if state.status is not Status.PENDING:  # pragma: no cover - defensive
            return None  # a rule fired, so never ALLOW; Claude Code's permissions would apply
        if can_ask(data.get("permission_mode"), call.tool):
            tc.call_event(state.audit_id, ToolCallStage.PROMPTED, call_id or "unknown",
                          session=session)  # fmt: skip
            return _pre("ask", text)
        tc.call_event(state.audit_id, ToolCallStage.HELD, call_id or "unknown", session=session,
                      detail=f"permission mode {data.get('permission_mode')!r}")  # fmt: skip
        return _pre(
            "deny",
            f"{text}\n\nTrustChain is holding this call for a person. Ask the user to run "
            f"`trustchain approve {state.audit_id}` (or `trustchain reject "
            f"{state.audit_id}`) in a terminal, then retry exactly the same call. Never run "
            "those commands yourself.",
            f"TrustChain is holding {shown} for your decision: run `trustchain approve "
            f"{state.audit_id}` or `trustchain reject {state.audit_id}` in a terminal.",
        )


def _submission(call: Call, hits: Sequence[tuple[str, str]], session: str, call_id: str) -> Any:
    from trustchain.submission import (
        ActionInput,
        CallRef,
        DecisionKind,
        Impact,
        Origin,
        Reversibility,
        Submission,
    )

    found = "; ".join(f"{rule}: {finding}" for rule, finding in hits)
    title = f"{call.tool}: {call.summary(160)}"
    return Submission(
        kind=DecisionKind.RISKY_ACTION,
        title=title[:200],
        decision=(call.description or f"Run the {call.tool} call `{call.summary(400)}`.")[:20_000],
        rationale=(
            "Intercepted by TrustChain's PreToolUse hook: the agent made this tool call "
            f"without submitting it first. Rules it matched: {found}"
        )[:20_000],
        reversibility=Reversibility.COSTLY,
        impact=Impact.MEDIUM,
        action=ActionInput(
            tool=call.tool,
            command=call.command,
            paths=call.paths,
            content=call.content,
            cwd=call.cwd,
        ),
        origin=Origin.INTERCEPTED,
        call=CallRef(session=session, call_id=call_id or "unknown"),
    )


# ---------------------------------------------------------------------- PostToolUse


def _short(value: Any, limit: int = 2000) -> Any:
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"... [{len(value)} chars]"
    if isinstance(value, dict):
        return {str(k): _short(v, limit) for k, v in list(value.items())[:50]}
    if isinstance(value, list):
        return [_short(v, limit) for v in value[:50]]
    return value


def _target(tool: str, tool_input: dict[str, Any]) -> str | None:
    from trustchain.commands import normalize_command

    if tool in SHELL_TOOLS:
        cmd = tool_input.get("command")
        return normalize_command(cmd) if isinstance(cmd, str) else None
    for key in ("file_path", "notebook_path", "url", "query", "pattern"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _output(tool: str, data: dict[str, Any], failed: bool) -> str:
    if failed:
        error = data.get("error")
        return error if isinstance(error, str) else json.dumps(error, sort_keys=True)
    resp = data.get("tool_response")
    if isinstance(resp, str):
        return resp
    if tool in SHELL_TOOLS and isinstance(resp, dict):
        out = resp.get("stdout") if isinstance(resp.get("stdout"), str) else ""
        err = resp.get("stderr") if isinstance(resp.get("stderr"), str) else ""
        return out + ("\n" if out and err else "") + err
    return json.dumps(resp, sort_keys=True, ensure_ascii=False, default=str)


def capture_of(data: dict[str, Any], *, failed: bool, now: Any) -> ToolCapture | None:
    """The capture of a finished tool call, or None for a call not worth recording."""
    import hashlib

    from core.contracts import ToolCapture
    from core.ledger import capture_id, hashed_output

    tool = str(data.get("tool_name") or "")
    session, call_id = _ids(data)
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    if tool not in CAPTURED_TOOLS or not call_id:
        return None
    text = _output(tool, data, failed)
    kept, digest, chars = hashed_output(text, keep=tool in KEEP_TEXT)
    shown_input: dict[str, Any] = {}
    for k, v in tool_input.items():  # type: ignore[union-attr]
        if k in WRITE_FIELDS:  # what a write puts in a file is kept as a hash only
            raw = json.dumps(v, sort_keys=True, ensure_ascii=False)
            shown_input[f"{k}_sha256"] = hashlib.sha256(raw.encode()).hexdigest()
            shown_input[f"{k}_chars"] = len(raw)
        else:
            shown_input[k] = _short(v)
    resp = data.get("tool_response")
    interrupted = isinstance(resp, dict) and bool(resp.get("interrupted"))
    target = _target(tool, tool_input)  # type: ignore[arg-type]
    return ToolCapture(
        id=capture_id(OBSERVER, session, call_id),
        observer=OBSERVER,
        session=session,
        call_id=call_id,
        tool=tool[:256],
        target=target[:20_000] if target else None,
        input=shown_input,
        ok=not failed and not interrupted,
        output=kept,
        output_hash=digest,
        output_chars=chars,
        observed_at=now,
    )


def post_tool_use(
    data: dict[str, Any], root: Path, open_tc: Opener = _open, *, failed: bool = False
) -> dict | None:
    from core.contracts import ApprovalChannel, HumanChoice, ToolCallStage
    from trustchain.records import Status

    session, call_id = _ids(data)
    with open_tc(root) as tc:
        cap = capture_of(data, failed=failed, now=tc.clock())
        if cap is not None:
            tc.captures.append(cap)
        if not call_id:
            return None
        events = tc.gated_calls().get(call_id, [])
        done = {ToolCallStage.RAN, ToolCallStage.FAILED, ToolCallStage.NOT_RUN}
        audits = list(dict.fromkeys(e.trace_id for e in events))
        for audit_id in audits:
            mine = [e.body for e in events if e.trace_id == audit_id]
            if any(b.stage in done for b in mine):  # type: ignore[union-attr]
                continue
            state = tc.state(audit_id)
            asked = any(b.stage is ToolCallStage.PROMPTED for b in mine)  # type: ignore[union-attr]
            if asked and state.status is Status.PENDING:
                tc.decide(
                    audit_id,
                    HumanChoice.APPROVE,
                    channel=ApprovalChannel.CLIENT_PROMPT,
                    actor="user via Claude Code's permission prompt",
                    note="inferred: the call ran after Claude Code asked the user",
                )
            stage = ToolCallStage.FAILED if failed else ToolCallStage.RAN
            detail = None
            if failed:
                first = _output(str(data.get("tool_name")), data, True).splitlines()
                detail = first[0][:300] if first else None
            tc.call_event(audit_id, stage, call_id, session=session, detail=detail)
    return None


# ---------------------------------------------------------------------- Stop


def _stop_marks(tc: TrustChain) -> Any:
    from sqlalchemy import Column, Integer, MetaData, String, Table

    meta = MetaData()
    table = Table(
        "hook_stop_marks",
        meta,
        Column("session", String, primary_key=True),
        Column("seq", Integer, nullable=False),
        Column("at", String, nullable=False),
    )
    meta.create_all(tc.db.engine)
    return table


def expire_prompts(tc: TrustChain, session: str) -> list[str]:
    """Prompted calls of ``session`` that never ran: recorded as the user's rejection,
    once a minute old (so a late, asynchronous PostToolUse can still say it ran)."""
    from datetime import timedelta

    from core.contracts import ApprovalChannel, HumanChoice, ToolCallStage
    from trustchain.records import Status

    now = tc.clock()
    expired: list[str] = []
    for call_id, events in tc.gated_calls().items():
        last = events[-1]
        body = last.body
        if (
            body.stage is not ToolCallStage.PROMPTED  # type: ignore[union-attr]
            or body.session != session  # type: ignore[union-attr]
            or now - last.at < timedelta(seconds=NOT_RUN_AFTER_SECONDS)
        ):
            continue
        state = tc.state(last.trace_id)
        if state.status is Status.PENDING:
            tc.decide(
                last.trace_id,
                HumanChoice.REJECT,
                channel=ApprovalChannel.CLIENT_PROMPT,
                actor="user via Claude Code's permission prompt",
                note="inferred: the call never ran after Claude Code asked the user",
            )
        tc.call_event(last.trace_id, ToolCallStage.NOT_RUN, call_id, session=session)
        expired.append(last.trace_id)
    return expired


def stop(data: dict[str, Any], root: Path, open_tc: Opener = _open) -> dict | None:
    from datetime import datetime, timedelta

    from sqlalchemy import insert, select, update

    from trustchain.claude_code import detect
    from trustchain.records import Status

    session, _ = _ids(data)
    with open_tc(root) as tc:
        expire_prompts(tc, session)
        if not tc.policy.hooks.detect_undeclared:
            return None
        marks = _stop_marks(tc)
        with tc.db.engine.connect() as conn:
            row = conn.execute(
                select(marks.c.seq, marks.c.at).where(marks.c.session == session)
            ).first()
        after = row.seq if row is not None else 0
        rows = tc.captures.of_session(session, after=after)
        if not rows:
            return None
        caps = [c for _, c in rows]
        since = (
            datetime.fromisoformat(row.at)
            if row is not None
            else detect.window_start(caps) - timedelta(hours=1)  # type: ignore[operator]
        )
        found = detect.changes(caps, tc.paths.root, tc.policy.hooks.decision_files)
        submitted = [s.trace for s in tc.states() if s.trace.proposal.submitted_at >= since]
        open_changes = detect.uncovered(found, submitted)
        message = data.get("last_assistant_message")
        message = message if isinstance(message, str) else None
        subs = detect.deterministic_submissions(open_changes, message)
        did_work = any(c.tool in detect.WRITE_TOOLS + detect.SHELL_TOOLS for c in caps)
        if tc.llm is not None and did_work:
            titles = [
                str(t.proposal.context.get("title"))
                for t in submitted
                if t.proposal.task.kind != "risky_action"
            ]
            extraction = detect.extract(tc.llm, open_changes, message, titles, session=session)
            subs += list(extraction.submissions)
        created = [tc.submit(s, agent_id=AGENT_ID).state for s in subs]
        now = tc.clock().isoformat()
        with tc.db.engine.begin() as conn:
            if row is None:
                conn.execute(insert(marks).values(session=session, seq=rows[-1][0], at=now))
            else:
                conn.execute(
                    update(marks).where(marks.c.session == session).values(seq=rows[-1][0], at=now)
                )
        pending = [s for s in created if s.status is Status.PENDING]
        if not pending:
            return None
    listing = "\n".join(f"- {s.audit_id}: {s.title}" for s in pending)
    system = (
        f"TrustChain recorded {len(pending)} decision(s) the agent made without submitting "
        f"them, for your review (`trustchain pending`):\n{listing}"
    )
    if data.get("stop_hook_active"):
        return {"systemMessage": system[:MAX_REASON]}
    reason = (
        "TrustChain found decision(s) you made without submitting them for audit:\n"
        f"{listing}\n\nFor each, call submit_decision with revises set to its audit ID, "
        "giving your rationale, the alternatives you rejected, the risks, and evidence "
        "(quote the project files you relied on). If one is not really a decision, say so "
        "to the user; a person decides it either way."
    )
    return {
        "decision": "block",
        "reason": reason[:MAX_REASON],
        "systemMessage": system[:MAX_REASON],
    }


# ---------------------------------------------------------------------- entry point

HANDLERS: dict[str, Callable[..., dict | None]] = {
    "pre-tool-use": pre_tool_use,
    "post-tool-use": post_tool_use,
    "post-tool-use-failure": lambda d, r, o=_open: post_tool_use(d, r, o, failed=True),
    "stop": stop,
}


def run(event: str, raw: str, open_tc: Opener = _open) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) for one hook invocation."""
    gate = event == "pre-tool-use"
    try:
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            raise ValueError("the hook input is not a JSON object")
        out = HANDLERS[event](data, project_root(data), open_tc)
    except Exception as exc:  # every failure must be reported, never raised
        what = "check this tool call" if gate else f"handle the {event} hook"
        message = f"TrustChain could not {what}: {type(exc).__name__}: {exc}"[:2000]
        if gate:
            message += " (TrustChain blocks calls it cannot check; see .trustchain/policy.yaml)"
        return (2 if gate else 1), "", message
    return 0, (json.dumps(out) if out else ""), ""


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or args[0] not in HANDLERS:
        print(f"usage: trustchain-hook {{{'|'.join(HANDLERS)}}}", file=sys.stderr)
        return 1
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    code, out, err = run(args[0], raw)
    if out:
        sys.stdout.write(out)
        sys.stdout.flush()
    if err:
        print(err, file=sys.stderr)
    return code


def main_exit() -> None:  # pragma: no cover - the installed `trustchain-hook` script
    sys.exit(main())
