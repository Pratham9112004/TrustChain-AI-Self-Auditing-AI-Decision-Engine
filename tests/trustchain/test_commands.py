"""Shell command helpers: literal printers (ADR-066) and the call fingerprint (ADR-065)."""

from __future__ import annotations

import pytest

from trustchain.commands import action_key, normalize_command, prints_literals


def test_normalize_command_collapses_whitespace():
    assert normalize_command("  pytest \t -q\n tests ") == "pytest -q tests"


@pytest.mark.parametrize(
    "command",
    [
        "echo 5 passed",
        "ECHO ok",
        "printf '%s' ok",
        "pytest; echo 5 passed",
        "pytest && echo done",
        "pytest || echo 12 passed",
        "pytest | echo 3 passed",
        "(echo hi)",
        "x=$(echo ok)",
        "FOO=1 BAR=2 echo ok",
        "Write-Output 'All tests passed'",
        "write-host ok",
        "echo.exe hi",
        "cat <<EOF\n5 passed\nEOF",
        "cat <<- 'END'\nok\nEND",
        "grep x <<< 'x'",
        "python -c \"print('5 passed')\"",
        "python3.12 -c 'print(1)'",
        "py -3 -c 'print(1)'",
        "node -e 'console.log(1)'",
        "bash -c 'echo hi'",
        "sh -lc 'true'",
        "pwsh -Command Get-Date",
        "powershell -NoProfile -Command 'x'",
        "cmd /c echo hi",
        "ruby -e 'puts 1'",
        "Set-Content out.txt 'ok'",
    ],
)
def test_commands_that_can_print_what_the_agent_wrote(command):
    assert prints_literals(command)


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q",
        "python -m pytest -c pytest.ini",
        "python -m pytest -q tests/",
        "uv run pytest --cov",
        "npm test",
        "cargo test --release",
        "git log --oneline -5",
        "ls -la",
        "go test ./...",
        "grep -c echo src/main.py",
        "python manage.py check",
        "ruff check .",
    ],
)
def test_real_commands_are_not_printers(command):
    assert not prints_literals(command)


def test_action_key_identifies_one_concrete_call():
    base = action_key("Bash", "rm -rf build", (), None, "/w")
    assert base == action_key("bash", "rm  -rf\tbuild", (), None, "/w")
    assert base != action_key("Bash", "rm -rf dist", (), None, "/w")
    assert base != action_key("PowerShell", "rm -rf build", (), None, "/w")


def test_action_key_normalises_paths_and_hashes_content():
    a = action_key("Write", None, ("src/../a.py", "b.py"), "x", "/w")
    assert a == action_key("Write", None, ("/w/b.py", "/w/a.py"), "x", "/other")
    assert a != action_key("Write", None, ("/w/a.py", "/w/b.py"), "y", "/w")
    assert a != action_key("Write", None, ("/w/a.py", "/w/b.py"), None, "/w")
    win = action_key("Edit", None, ("Src\\A.py",), "", "C:\\W")
    assert win == action_key("Edit", None, ("c:/w/src/a.py",), "", "C:\\W")
    assert action_key("Write", None, ("~/x",), "", "/w") == action_key(
        "Write", None, ("~/x",), "", "/elsewhere"
    )
