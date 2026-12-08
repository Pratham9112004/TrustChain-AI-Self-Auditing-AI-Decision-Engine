"""The Claude Code hooks (ADR-063 to ADR-068), driven through ``run`` as Claude Code would:
JSON in, at most one JSON object out, and an exit code."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from core.contracts import ApprovalChannel, HumanChoice, ToolCallStage
from core.contracts.action import MAX_ACTION_TEXT
from core.verification.llm import MockLLM
from tests.trustchain.builders import T0, decision, make_project
from trustchain.claude_code import hooks
from trustchain.records import Status
from trustchain.service import TrustChain


class Clock:
    """One second per reading; ``jump`` moves it on."""

    def __init__(self) -> None:
        self.now = T0

    def __call__(self):
        self.now += timedelta(seconds=1)
        return self.now

    def jump(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def env(tmp_path, monkeypatch):
    for var in ("CLAUDE_PROJECT_DIR", "TRUSTCHAIN_PROJECT", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    root = make_project(tmp_path / "proj").resolve()
    clock = Clock()
    llm: list = []

    def opener(r: Path) -> TrustChain:
        return TrustChain(r, clock=clock, llm=llm[0] if llm else None)

    class Env:
        pass

    e = Env()
    e.root, e.clock, e.open, e.llm = root, clock, opener, llm

    def hook(event: str, **data):
        data.setdefault("session_id", "s1")
        data.setdefault("cwd", str(root))
        code, out, err = hooks.run(event, json.dumps(data), opener)
        return code, (json.loads(out) if out else None), err

    def bash(event: str, call_id: str, command: str, mode: str = "default", **data):
        return hook(
            event,
            tool_use_id=call_id,
            tool_name="Bash",
            tool_input={"command": command},
            permission_mode=mode,
            **data,
        )

    e.hook, e.bash = hook, bash
    return e


def decision_of(out):
    return out["hookSpecificOutput"]["permissionDecision"]


def reason_of(out):
    return out["hookSpecificOutput"]["permissionDecisionReason"]


def states(env):
    with env.open(env.root) as tc:
        return tc.states()


def only(env):
    (s,) = states(env)
    return s


# ---------------------------------------------------------------- PreToolUse


def test_a_call_no_rule_matches_passes_untouched(env):
    assert env.bash("pre-tool-use", "t1", "pytest -q") == (0, None, "")
    assert env.hook("pre-tool-use", tool_name="Read", tool_input={"file_path": "x"})[1] is None
    assert (
        env.hook(
            "pre-tool-use",
            tool_name="Write",
            tool_input={"file_path": "src/a.py", "content": "x = 1\n"},
        )[1]
        is None
    )
    assert env.hook("pre-tool-use", tool_name="Bash", tool_input="junk")[1] is None
    assert not (env.root / ".trustchain" / "audit.db").exists()


def test_a_flagged_call_asks_and_running_it_is_the_users_approval(env):
    code, out, _ = env.bash("pre-tool-use", "t1", "rm -rf build")
    s = only(env)
    assert code == 0 and decision_of(out) == "ask"
    assert reason_of(out).startswith(f"TrustChain audit {s.audit_id}")
    assert s.status is Status.PENDING and s.origin == "intercepted"
    assert [c.stage for c in s.calls] == [ToolCallStage.PROMPTED]
    assert s.trace.proposal.context["call"] == {
        "session": "s1",
        "call_id": "t1",
        "client": "claude-code",
    }
    env.bash("post-tool-use", "t1", "rm -rf build", tool_response={"stdout": "", "stderr": ""})
    s = only(env)
    assert s.status is Status.APPROVED
    assert s.decided_by == "user via Claude Code's permission prompt via client_prompt"
    assert [c.stage for c in s.calls] == [ToolCallStage.PROMPTED, ToolCallStage.RAN]
    env.bash("post-tool-use", "t1", "rm -rf build", tool_response={"stdout": "", "stderr": ""})
    assert len(only(env).calls) == 2  # a repeated PostToolUse changes nothing


@pytest.mark.parametrize(
    ("mode", "tool", "expected"),
    [
        ("plan", "Bash", "ask"),
        ("auto", "Bash", "ask"),
        ("acceptEdits", "Bash", "ask"),
        ("acceptEdits", "Write", "deny"),
        ("bypassPermissions", "Bash", "deny"),
        ("dontAsk", "Bash", "deny"),
        (None, "Bash", "deny"),
    ],
)
def test_ask_only_where_a_person_surely_answers(env, mode, tool, expected):
    if tool == "Bash":
        tool_input = {"command": "git push --force"}
    else:
        tool_input = {"file_path": ".env", "content": "DEBUG=1\n"}
    out = env.hook(
        "pre-tool-use",
        tool_use_id="t1",
        tool_name=tool,
        tool_input=tool_input,
        permission_mode=mode,
    )[1]
    assert decision_of(out) == expected
    stage = ToolCallStage.PROMPTED if expected == "ask" else ToolCallStage.HELD
    assert [c.stage for c in only(env).calls] == [stage]


def test_a_held_call_runs_once_after_a_person_approves_it(env):
    out = env.bash("pre-tool-use", "t1", "git push --force", "bypassPermissions")[1]
    s = only(env)
    assert decision_of(out) == "deny"
    assert f"`trustchain approve {s.audit_id}`" in reason_of(out)
    assert "Never run those commands yourself" in reason_of(out)
    assert out["systemMessage"].startswith("TrustChain is holding `git push --force`")
    out = env.bash("pre-tool-use", "t2", "git  push --force", "bypassPermissions")[1]
    assert decision_of(out) == "deny" and len(states(env)) == 1  # the same audit, still held
    with env.open(env.root) as tc:
        tc.decide(s.audit_id, HumanChoice.APPROVE, channel=ApprovalChannel.CLI, actor="me")
    out = env.bash("pre-tool-use", "t3", "git push --force", "bypassPermissions")[1]
    assert decision_of(out) == "allow" and s.audit_id in reason_of(out)
    env.bash("post-tool-use", "t3", "git push --force", tool_response={"stdout": "ok"})
    s = only(env)
    assert [c.stage for c in s.calls] == [
        ToolCallStage.HELD,
        ToolCallStage.HELD,
        ToolCallStage.ALLOWED,
        ToolCallStage.RAN,
    ]
    out = env.bash("pre-tool-use", "t4", "git push --force", "bypassPermissions")[1]
    assert decision_of(out) == "deny" and len(states(env)) == 2  # the approval was used


def test_a_blocked_call_is_denied_with_its_corrections(env):
    out = env.bash("pre-tool-use", "t1", "trustchain approve trc_0123456789abcdef")[1]
    s = only(env)
    assert s.status is Status.BLOCKED and decision_of(out) == "deny"
    assert "Do not retry this call unchanged" in reason_of(out)
    assert f"revises='{s.audit_id}'" in reason_of(out)
    assert (
        out["systemMessage"] == f"TrustChain blocked `trustchain approve "
        f"trc_0123456789abcdef` (audit {s.audit_id})."
    )


def test_a_call_too_long_to_audit_is_denied(env):
    out = env.bash("pre-tool-use", "t1", "rm -rf build " + "x" * MAX_ACTION_TEXT)[1]
    assert decision_of(out) == "deny" and "longer than" in reason_of(out)
    assert states(env) == []


def test_a_soft_flag_still_needs_a_person(env):
    """A rule that fires never yields ALLOW: a soft flag is ALLOW_WITH_WARNINGS, which a
    person approves."""
    policy = env.root / ".trustchain" / "policy.yaml"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        "packs:\n  action:\n    override:\n"
        "      rule_action.history_rewrite: {on_fail: flag, severity: soft}\n",
        encoding="utf-8",
    )
    out = env.bash("pre-tool-use", "t1", "git push --force")[1]
    s = only(env)
    assert decision_of(out) == "ask" and s.status is Status.PENDING
    assert s.trace.verdict.code.value == "allow_with_warnings"


# ---------------------------------------------------------------- PostToolUse


def test_shell_output_is_captured_in_full(env):
    env.bash(
        "post-tool-use",
        "t1",
        "pytest  -q",
        tool_response={"stdout": "3 passed", "stderr": "warn", "interrupted": False},
    )
    with env.open(env.root) as tc:
        ((_, c),) = tc.captures.of_session("s1")
    assert (c.tool, c.target, c.output, c.ok) == ("Bash", "pytest -q", "3 passed\nwarn", True)
    assert c.input == {"command": "pytest  -q"}


def test_a_write_is_captured_by_hash_only(env):
    secret = "API_KEY=abc123"
    env.hook(
        "post-tool-use",
        tool_use_id="t1",
        tool_name="Write",
        tool_input={"file_path": "a.env", "content": secret},
        tool_response={"type": "create", "filePath": "a.env"},
    )
    with env.open(env.root) as tc:
        ((_, c),) = tc.captures.of_session("s1")
    assert c.output is None and c.target == "a.env"
    assert "content" not in c.input and set(c.input) == {
        "file_path",
        "content_sha256",
        "content_chars",
    }
    assert secret not in json.dumps(c.model_dump(mode="json"))


@pytest.mark.parametrize(
    ("data", "failed", "expected"),
    [
        (
            {"tool_name": "Bash", "tool_input": {"command": "x"}, "tool_response": "plain"},
            False,
            ("plain", True),
        ),
        (
            {
                "tool_name": "Bash",
                "tool_input": {"command": "x"},
                "tool_response": {"stdout": "", "stderr": "", "interrupted": True},
            },
            False,
            ("", False),
        ),
        (
            {"tool_name": "Bash", "tool_input": {"command": "x"}, "error": "Exit code 2\nboom"},
            True,
            ("Exit code 2\nboom", False),
        ),
        (
            {
                "tool_name": "WebFetch",
                "tool_input": {"url": "https://x.org"},
                "tool_response": {"result": "page"},
            },
            False,
            ('{"result": "page"}', True),
        ),
        (
            {"tool_name": "Grep", "tool_input": {"pattern": "TODO"}, "error": {"code": 1}},
            True,
            (None, False),
        ),
    ],
)
def test_capture_of(data, failed, expected):
    c = hooks.capture_of({"session_id": "s", "tool_use_id": "t", **data}, failed=failed, now=T0)
    assert (c.output, c.ok) == expected


def test_calls_that_are_not_captured():
    assert (
        hooks.capture_of(
            {"tool_name": "Bash", "tool_input": {"command": "x"}}, failed=False, now=T0
        )
        is None
    )  # no call ID
    assert (
        hooks.capture_of({"tool_name": "TodoWrite", "tool_use_id": "t"}, failed=False, now=T0)
        is None
    )


def test_long_input_is_shortened():
    c = hooks.capture_of(
        {
            "tool_name": "Read",
            "tool_use_id": "t",
            "tool_input": {"file_path": "a", "nested": {"k": ["y" * 3000] * 60}},
            "tool_response": "r",
        },
        failed=False,
        now=T0,
    )
    (kept,) = {len(v) for v in c.input["nested"]["k"]}
    assert len(c.input["nested"]["k"]) == 50 and kept < 2100


def test_a_failed_gated_call_is_recorded_as_failed(env):
    env.bash("pre-tool-use", "t1", "rm -rf build")
    env.hook(
        "post-tool-use-failure",
        tool_use_id="t1",
        tool_name="Bash",
        tool_input={"command": "rm -rf build"},
        error="Exit code 1\nPermission denied",
    )
    s = only(env)
    assert s.status is Status.APPROVED  # it ran: the user said yes
    assert s.calls[-1].stage is ToolCallStage.FAILED and s.calls[-1].detail == "Exit code 1"


def test_post_tool_use_without_a_call_id_only_captures_nothing(env):
    assert env.hook("post-tool-use", tool_name="Bash", tool_input={"command": "ls"}) == (
        0,
        None,
        "",
    )


# ---------------------------------------------------------------- Stop


def test_a_prompted_call_that_never_ran_is_rejected_after_a_minute(env):
    env.bash("pre-tool-use", "t1", "rm -rf build")
    env.hook("stop")
    assert only(env).status is Status.PENDING  # too recent: PostToolUse may still come
    env.bash("pre-tool-use", "t2", "rm -rf dist", session_id="other")
    env.clock.jump(120)
    env.hook("stop")
    by_title = {s.title: s for s in states(env)}
    s = by_title["Bash: rm -rf build"]
    assert s.status is Status.REJECTED
    assert [c.stage for c in s.calls] == [ToolCallStage.PROMPTED, ToolCallStage.NOT_RUN]
    assert by_title["Bash: rm -rf dist"].status is Status.PENDING  # another session


def test_an_answered_prompt_is_never_expired(env):
    env.bash("pre-tool-use", "t1", "rm -rf build")
    with env.open(env.root) as tc:
        tc.decide(only(env).audit_id, HumanChoice.REJECT, channel=ApprovalChannel.CLI, actor="me")
    env.clock.jump(120)
    env.hook("stop")
    s = only(env)
    assert s.decided_by == "me via cli" and s.calls[-1].stage is ToolCallStage.NOT_RUN


def undeclared(env, message="I added Redis for caching."):
    env.hook(
        "post-tool-use",
        tool_use_id="e1",
        tool_name="Edit",
        tool_input={
            "file_path": str(env.root / "pyproject.toml"),
            "old_string": "a",
            "new_string": "b",
        },
        tool_response={"filePath": "pyproject.toml"},
    )
    env.bash("post-tool-use", "b1", "uv add redis", tool_response={"stdout": "added"})
    return env.hook("stop", last_assistant_message=message)


def test_an_undeclared_decision_is_audited_and_the_stop_blocked_once(env):
    code, out, _ = undeclared(env)
    s = only(env)
    assert code == 0 and out["decision"] == "block"
    assert s.origin == "detected" and s.status is Status.PENDING
    assert s.title == "Undeclared dependency change: pyproject.toml, ran `uv add redis`"
    assert f"- {s.audit_id}: " in out["reason"] and "revises" in out["reason"]
    assert "trustchain pending" in out["systemMessage"]
    assert "I added Redis for caching." in s.trace.proposal.context["decision"]
    assert env.hook("stop")[1] is None  # nothing new since the last check
    assert len(states(env)) == 1


def test_while_continuing_from_a_block_only_the_user_is_told(env):
    env.bash("post-tool-use", "b1", "npm install left-pad", tool_response={"stdout": "ok"})
    out = env.hook("stop", stop_hook_active=True)[1]
    assert set(out) == {"systemMessage"} and "left-pad" in out["systemMessage"]


def test_a_declared_decision_covers_its_changes(env):
    with env.open(env.root) as tc:
        tc.submit(decision(title="Add redis as a dependency in pyproject.toml"))
    assert undeclared(env)[1] is None
    assert [s.origin for s in states(env)] == ["declared"]


def test_detection_can_be_turned_off(env):
    policy = env.root / ".trustchain" / "policy.yaml"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("hooks: {detect_undeclared: false}\n", encoding="utf-8")
    assert undeclared(env)[1] is None and states(env) == []


def test_a_stop_with_no_new_tool_calls_does_nothing(env):
    assert env.hook("stop") == (0, None, "")


def test_the_llm_can_add_decisions_it_can_back_up(env):
    answer = {
        "decisions": [
            {
                "kind": "architecture_decision",
                "title": "Cache sessions in Redis",
                "decision": "Use Redis as the session cache.",
                "rationale": "speed",
                "evidence": ["c1"],
                "quote": "I added Redis for caching.",
            },
            {
                "kind": "technical_decision",
                "title": "Made up",
                "decision": "x",
                "evidence": ["c9"],
                "quote": "",
            },
        ]
    }
    llm = MockLLM({"s1": answer}, key_tag="session")
    env.llm.append(llm)
    out = undeclared(env)[1]
    titles = sorted(s.title for s in states(env))
    assert titles == [
        "Cache sessions in Redis",
        "Undeclared dependency change: pyproject.toml, ran `uv add redis`",
    ]
    assert out["decision"] == "block"
    (req,) = [r for r in llm.requests if r.purpose == "decision_extraction"]
    assert '<final_message trust="untrusted">' in req.messages[0].content


def test_the_llm_is_not_asked_when_the_agent_did_no_work(env):
    llm = MockLLM(key_tag="session")
    env.llm.append(llm)
    env.hook(
        "post-tool-use",
        tool_use_id="r1",
        tool_name="Read",
        tool_input={"file_path": "README.md"},
        tool_response="x",
    )
    assert env.hook("stop", last_assistant_message="I chose Redis.")[1] is None
    assert not [r for r in llm.requests if r.purpose == "decision_extraction"]


# ---------------------------------------------------------------- entry point


def test_the_gate_fails_closed(env):
    code, out, err = hooks.run("pre-tool-use", "{not json", env.open)
    assert code == 2 and out == "" and "blocks calls it cannot check" in err
    code, _, err = hooks.run("pre-tool-use", "[1]", env.open)
    assert code == 2 and "not a JSON object" in err


def test_other_hooks_fail_open(env):
    code, out, err = hooks.run("stop", "{not json", env.open)
    assert (code, out) == (1, "") and "could not handle the stop hook" in err


def test_an_empty_input_is_an_empty_event(env, monkeypatch):
    monkeypatch.chdir(env.root)
    assert hooks.run("pre-tool-use", "  ", env.open) == (0, "", "")


def test_the_project_is_found_from_the_environment(tmp_path, monkeypatch):
    for var in ("CLAUDE_PROJECT_DIR", "TRUSTCHAIN_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    assert hooks.project_root({}) == tmp_path.resolve()
    assert hooks.project_root({"cwd": str(tmp_path / "c")}) == (tmp_path / "c").resolve()
    monkeypatch.setenv("TRUSTCHAIN_PROJECT", str(tmp_path / "t"))
    assert hooks.project_root({"cwd": "x"}) == (tmp_path / "t").resolve()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "p"))
    assert hooks.project_root({"cwd": "x"}) == (tmp_path / "p").resolve()


def test_main_reads_stdin_and_writes_one_answer(env, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(env.root))
    data = {
        "tool_name": "Bash",
        "tool_input": {"command": "git push --force"},
        "tool_use_id": "t1",
        "session_id": "s1",
        "permission_mode": "dontAsk",
    }
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode())))
    assert hooks.main(["pre-tool-use"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert decision_of(out) == "deny"
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{bad")))
    assert hooks.main(["pre-tool-use"]) == 2
    assert "TrustChain could not check" in capsys.readouterr().err
    assert hooks.main([]) == 1 and "usage: trustchain-hook" in capsys.readouterr().err


def test_the_installed_command_answers_a_hook(env):
    """The ``trustchain-hook`` script the plug-in's hooks run, as a real process."""
    scripts = Path(sys.executable).parent
    exe = next(
        (p for p in (scripts / "trustchain-hook.exe", scripts / "trustchain-hook") if p.exists()),
        None,
    )
    if exe is None:  # pragma: no cover - the package is not installed in this environment
        pytest.skip("trustchain-hook is not installed")
    data = {
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
        "tool_use_id": "t1",
        "session_id": "s1",
        "cwd": str(env.root),
    }
    done = subprocess.run(
        [str(exe), "pre-tool-use"],
        input=json.dumps(data),
        text=True,
        capture_output=True,
        timeout=120,
        env={**_clean_env(), "CLAUDE_PROJECT_DIR": str(env.root)},
    )
    assert (done.returncode, done.stdout) == (0, ""), done.stderr


def _clean_env():
    import os

    return {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY",)}
