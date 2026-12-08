"""The PreToolUse quick check (ADR-063): tool input to action, the rule cache, matching."""

from __future__ import annotations

import json
import os

import pytest

from trustchain.claude_code.gate import (
    CACHE_FILE,
    STATE_DIR,
    Call,
    build_rules,
    cache_key,
    flagged,
    gate_rules,
    tool_call,
)


@pytest.mark.parametrize(
    ("tool", "tool_input", "expected"),
    [
        ("Bash", {"command": "ls", "description": "list"}, ("ls", (), None, "list")),
        ("PowerShell", {"command": "Get-ChildItem"}, ("Get-ChildItem", (), None, None)),
        ("Write", {"file_path": "a.py", "content": "x"}, (None, ("a.py",), "x", None)),
        (
            "Edit",
            {"file_path": "a.py", "old_string": "o", "new_string": "n"},
            (None, ("a.py",), "n", None),
        ),
        (
            "MultiEdit",
            {
                "file_path": "a.py",
                "edits": [{"new_string": "1"}, "junk", {"new_string": "2"}, {"old_string": "x"}],
            },
            (None, ("a.py",), "1\n2", None),
        ),
        ("MultiEdit", {"file_path": "a.py", "edits": "nope"}, (None, ("a.py",), "", None)),
        (
            "NotebookEdit",
            {"notebook_path": "n.ipynb", "new_source": "print(1)"},
            (None, ("n.ipynb",), "print(1)", None),
        ),
        ("Write", {"file_path": "a.py", "content": 3}, (None, ("a.py",), None, None)),
    ],
)
def test_tool_input_becomes_an_action(tool, tool_input, expected):
    call = tool_call(tool, tool_input, "/w")
    assert call is not None
    assert (call.command, call.paths, call.content, call.description) == expected
    assert call.tool == tool and call.cwd == "/w"


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": "a"}),
        ("Bash", {}),
        ("Bash", {"command": ""}),
        ("Write", {"content": "x"}),
        ("Edit", {"file_path": 3}),
    ],
)
def test_calls_that_are_not_gated(tool, tool_input):
    assert tool_call(tool, tool_input, "/w") is None


def test_summary_is_one_short_line():
    assert Call("Bash", "rm  -rf\n build", (), None, "/w").summary() == "rm -rf build"
    assert Call("Write", None, ("a", "b"), "x", "/w").summary() == "a, b"
    assert Call("Bash", "x" * 100, (), None, "/w").summary(10) == "xxxxxxx..."


def test_the_rules_come_from_the_real_packs_and_are_cached(tmp_path):
    rules = gate_rules(tmp_path)
    ids = {r["id"] for r in rules}
    assert "rule_action.auditor_is_off_limits" in ids
    assert rules == build_rules(tmp_path)
    cached = json.loads((tmp_path / STATE_DIR / CACHE_FILE).read_text(encoding="utf-8"))
    assert cached == {"key": cache_key(tmp_path), "rules": rules}


def test_the_cache_is_used_while_current_and_rebuilt_when_the_policy_changes(tmp_path):
    gate_rules(tmp_path)
    path = tmp_path / STATE_DIR / CACHE_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    data["rules"] = [{"marker": True}]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert gate_rules(tmp_path) == [{"marker": True}]  # served from the cache
    policy = tmp_path / STATE_DIR / "policy.yaml"
    policy.write_text(
        "packs: {action: {disable: [rule_action.auditor_is_off_limits]}}\n",
        encoding="utf-8",
    )
    rules = gate_rules(tmp_path)
    assert {"marker": True} not in rules
    assert "rule_action.auditor_is_off_limits" not in {r["id"] for r in rules}


@pytest.mark.parametrize("junk", ["not json", "[1, 2]", '{"key": "x"}'])
def test_a_broken_cache_is_rebuilt(tmp_path, junk):
    path = tmp_path / STATE_DIR / CACHE_FILE
    path.parent.mkdir(parents=True)
    path.write_text(junk, encoding="utf-8")
    assert gate_rules(tmp_path) == build_rules(tmp_path)


def test_a_cache_key_changes_with_the_policy_file(tmp_path):
    before = cache_key(tmp_path)
    policy = tmp_path / STATE_DIR / "policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text("requirements: [A.md]\n", encoding="utf-8")
    after = cache_key(tmp_path)
    assert before != after
    st = policy.stat()
    os.utime(policy, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
    assert cache_key(tmp_path) != after


def test_flagged_names_each_rule_and_finding(tmp_path):
    rules = gate_rules(tmp_path)
    ws = str(tmp_path)
    hits = flagged(Call("Bash", "git push --force origin main", (), None, ws), rules, ws)
    assert [r for r, _ in hits] == ["rule_action.history_rewrite"]
    assert flagged(Call("Bash", "ls -la", (), None, ws), rules, ws) == []
    hits = flagged(Call("Write", None, (".trustchain/policy.yaml",), "x", ws), rules, ws)
    assert "rule_action.auditor_files" in {r for r, _ in hits}
