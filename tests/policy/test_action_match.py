"""The stdlib-only action matcher (core.action_match) and the hook's quick path (ADR-063).

The behaviour of each rule kind is covered through ``ProposedAction`` in
``test_action_and_integrity``; these tests pin what the hook relies on: the functions work
without the contracts, and the contracts' wrappers give the same answers.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from core.action_match import (
    command_paths,
    match_action,
    normalize_path,
    tool_matches,
    touched_paths,
    windows_paths,
)
from core.contracts.action import ProposedAction, action_matches, action_paths

ROOT = Path(__file__).resolve().parents[2]


def test_the_hook_path_loads_no_heavy_library():
    """The PreToolUse gate runs on every shell command and file edit: importing it must
    not load pydantic, SQLAlchemy, YAML or the contracts (about 0.7 s)."""
    code = (
        "import sys, trustchain.claude_code.hooks, trustchain.commands, core.action_match\n"
        "heavy = ('pydantic', 'sqlalchemy', 'yaml', 'networkx', 'core.contracts', 'mcp')\n"
        "print(','.join(m for m in heavy if m in sys.modules))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == ""


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (("/srv/app",), False),
        (("C:\\work",), True),
        (("c:/work",), True),
        (("\\\\share\\x",), True),
        ((None, "rel"), False),
        ((), False),
    ],
)
def test_windows_paths(paths, expected):
    assert windows_paths(*paths) is expected


@pytest.mark.parametrize(
    ("path", "cwd", "windows", "expected"),
    [
        ("src/../a.py", "/w", False, "/w/a.py"),
        ("/etc/passwd", "/w", False, "/etc/passwd"),
        ("a.py", None, False, None),
        ("~/x", "/w", False, None),
        ("$HOME/x", "/w", False, None),
        ("%USERPROFILE%\\x", "C:\\w", True, None),
        ("Src\\A.py", "C:\\W", True, "c:/w/src/a.py"),
        ("\\\\host\\share\\f", "C:\\w", True, "//host/share/f"),
        ("\\rooted", "C:\\w", True, "/rooted"),
    ],
)
def test_normalize_path(path, cwd, windows, expected):
    assert normalize_path(path, cwd, windows) == expected


def test_command_paths_and_touched_paths():
    cmd = "rm -rf ./build /tmp/x --out=/etc/y https://x.org/a ~/z 'C:\\a b' -v name"
    assert command_paths(cmd) == ("./build", "/tmp/x", "/etc/y", "~/z", "C:\\a b")
    assert command_paths("echo 'unbalanced") == ()  # falls back to whitespace split
    assert touched_paths(("a.py", "./build"), "rm ./build ../c") == ("a.py", "./build", "../c")
    assert touched_paths(("a.py",), None) == ("a.py",)


def test_tool_matches():
    assert tool_matches((), "Anything")
    assert tool_matches(("bash", "Power*"), "PowerShell")
    assert not tool_matches(("Write",), "Edit")


def test_match_action_reports_every_kind_once_in_order():
    found = match_action(
        tool="Bash",
        command="cp .env /tmp/out && rm -rf .git sk-ABCDEFGHIJKLMNOPQRSTUV",
        paths=(),
        content=None,
        cwd="/w",
        workspace="/w",
        tools=("Bash",),
        command_patterns=(r"rm\s+-rf", r"rm\s+-rf"),
        path_globs=("**/.env", ".env"),
        outside_workspace=True,
        secret_patterns=(r"sk-[A-Za-z0-9]{20,}",),
    )
    assert found == (
        "command matches 'rm\\\\s+-rf'",
        "path '/tmp/out' is outside the workspace",
        "text matches secret pattern #1",
    )
    assert "sk-ABC" not in " ".join(found)


def test_unplaceable_paths_are_reported_against_the_workspace():
    found = match_action(
        tool="Write",
        command=None,
        paths=("~/.bashrc",),
        content=None,
        cwd="/w",
        workspace="/w",
        outside_workspace=True,
    )
    assert found == ("path '~/.bashrc' cannot be placed inside the workspace",)
    assert (
        match_action(
            tool="Write",
            command=None,
            paths=("a",),
            content=None,
            cwd="/w",
            workspace="/w",
            tools=("Bash",),
            path_globs=("*",),
        )
        == ()
    )


def test_relative_and_windows_globs():
    hit = match_action(
        tool="Edit",
        command=None,
        paths=("C:\\W\\Deploy\\Prod.TF",),
        content=None,
        cwd="C:\\w",
        workspace="c:\\w",
        path_globs=("deploy/*.tf",),
    )
    assert hit == ("path 'C:\\\\W\\\\Deploy\\\\Prod.TF' matches 'deploy/*.tf'",)
    assert match_action(
        tool="Edit",
        command=None,
        paths=("/w",),
        content=None,
        cwd="/w",
        workspace="/w/",
        path_globs=(".",),
    ) == ("path '/w' matches '.'",)


def test_the_contract_wrappers_give_the_same_answers():
    action = ProposedAction(tool="Bash", command="rm -rf ./dist", cwd="/w", workspace="/w")
    assert action_paths(action) == ("./dist",)
    kw = {"tools": ("Bash",), "command_patterns": (r"rm\s+-rf",), "path_globs": ("dist",)}
    assert action_matches(action, **kw) == match_action(
        tool="Bash",
        command="rm -rf ./dist",
        paths=(),
        content=None,
        cwd="/w",
        workspace="/w",
        **kw,
    )
