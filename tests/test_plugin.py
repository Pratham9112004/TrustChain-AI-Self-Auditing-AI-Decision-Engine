"""The Claude Code plug-in's packaging (ADR-062): manifests that agree with each other
and with the code they point at."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from trustchain.claude_code import hooks
from trustchain.claude_code.gate import GATED_TOOLS

ROOT = Path(__file__).resolve().parents[1]


def load(rel: str):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def pyproject():
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_the_plugin_manifest_matches_the_package(pyproject):
    plugin = load(".claude-plugin/plugin.json")
    assert plugin["name"] == "trustchain"
    assert plugin["version"] == pyproject["project"]["version"]
    server = plugin["mcpServers"]["trustchain"]
    assert server["command"] == "uv"
    args = server["args"]
    assert args[args.index("--project") + 1] == "${CLAUDE_PLUGIN_ROOT}"
    script = args[args.index("--project") + 2]
    assert script in pyproject["project"]["scripts"]
    assert args[-2:] == ["--project", "${CLAUDE_PROJECT_DIR}"]


def test_the_marketplace_lists_the_plugin_at_its_root():
    market = load(".claude-plugin/marketplace.json")
    (entry,) = market["plugins"]
    assert (entry["name"], entry["source"]) == ("trustchain", ".")


def test_the_hook_command_is_an_installed_script(pyproject):
    target = pyproject["project"]["scripts"]["trustchain-hook"]
    module, func = target.split(":")
    assert (module, func) == ("trustchain.claude_code.hooks", "main_exit")


def commands():
    for event, groups in load("hooks/hooks.json")["hooks"].items():
        for group in groups:
            for h in group["hooks"]:
                yield event, group.get("matcher"), h


def test_every_hook_runs_a_script_that_exists_with_a_known_event():
    seen = set()
    for event, _, h in commands():
        assert h["type"] == "command"
        m = re.fullmatch(
            r'bash "\$\{CLAUDE_PLUGIN_ROOT\}/(hooks/[\w.]+)"(?: ([\w-]+))?', h["command"]
        )
        assert m, h["command"]
        assert (ROOT / m[1]).is_file()
        if m[1] == "hooks/run.sh":
            assert m[2] in hooks.HANDLERS
            seen.add((event, m[2]))
    assert seen == {
        ("PreToolUse", "pre-tool-use"),
        ("PostToolUse", "post-tool-use"),
        ("PostToolUseFailure", "post-tool-use-failure"),
        ("Stop", "stop"),
    }


def test_the_matchers_cover_what_the_code_handles():
    by_event = {event: (matcher, h) for event, matcher, h in commands()}
    pre_matcher, pre = by_event["PreToolUse"]
    assert set(pre_matcher.split("|")) == set(GATED_TOOLS)
    assert pre.get("onFailure") == "block" and not pre.get("async")  # the gate fails closed
    for event in ("PostToolUse", "PostToolUseFailure"):
        matcher, h = by_event[event]
        assert set(matcher.split("|")) == set(hooks.CAPTURED_TOOLS)
        assert h["async"] is True
    assert not by_event["Stop"][1].get("async")


def test_the_skill_names_the_plugin_tools():
    text = (ROOT / "skills/trustchain/SKILL.md").read_text(encoding="utf-8")
    front = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    assert front
    fields = dict(line.split(": ", 1) for line in front[1].splitlines())
    assert fields["name"] == "trustchain"
    assert 50 < len(fields["description"]) <= 1536
    assert "submit_decision" in text


def _bash() -> str | None:
    """Git's bash on Windows (what Claude Code runs hooks with; ``bash`` on PATH may be
    WSL's launcher), else the bash on PATH."""
    if os.name == "nt":
        git = shutil.which("git")
        found = [Path(git).resolve().parents[i] / "bin" / "bash.exe" for i in (1, 2)] if git else []
        return next((str(p) for p in found if p.exists()), None)
    return shutil.which("bash")


@pytest.mark.skipif(_bash() is None, reason="needs bash")
def test_run_sh_answers_a_hook(tmp_path):
    """The script the hooks run, end to end: an unflagged call passes with no output."""
    project = tmp_path / "proj"
    project.mkdir()
    data = {
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
        "tool_use_id": "t1",
        "session_id": "s1",
        "cwd": str(project),
    }
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env |= {"CLAUDE_PLUGIN_ROOT": ROOT.as_posix(), "CLAUDE_PROJECT_DIR": str(project)}
    done = subprocess.run(
        [_bash(), (ROOT / "hooks/run.sh").as_posix(), "pre-tool-use"],
        input=json.dumps(data),
        text=True,
        capture_output=True,
        env=env,
        timeout=180,
    )
    assert (done.returncode, done.stdout) == (0, ""), done.stderr
