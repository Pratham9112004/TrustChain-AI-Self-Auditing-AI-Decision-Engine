"""The Python examples in README.md must actually run (they are user-facing contracts)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BLOCK = re.compile(r"```python\n(.*?)```", re.DOTALL)


def readme_blocks() -> list[str]:
    return BLOCK.findall((ROOT / "README.md").read_text(encoding="utf-8"))


def test_readme_has_python_examples():
    assert len(readme_blocks()) >= 2


@pytest.mark.parametrize("index", range(len(readme_blocks())))
def test_readme_example_runs(index, monkeypatch, capsys):
    monkeypatch.chdir(ROOT)  # examples use repo-relative paths
    exec(compile(readme_blocks()[index], f"README.md[python block {index}]", "exec"), {})
    assert capsys.readouterr().out  # every example prints what it demonstrates
