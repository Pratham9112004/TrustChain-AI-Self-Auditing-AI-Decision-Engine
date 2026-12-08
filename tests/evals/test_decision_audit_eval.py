"""The decision-audit eval (ADR-061): the committed report is what the code produces, and
its headline numbers are pinned, so a change that moves them shows up here."""

from __future__ import annotations

import json
from collections import Counter

import pytest

from evals.decision_audit import __main__ as cli
from evals.decision_audit.dataset import CASES, VERDICTS, load_cases
from evals.decision_audit.run import evaluate, render_report


@pytest.fixture(scope="module")
def cases():
    return load_cases()


@pytest.fixture(scope="module")
def results(cases):
    return evaluate(cases)


def test_the_labelled_set_has_the_planned_shape(cases):
    assert len(cases) == 47
    assert Counter(c.group for c in cases) == {
        "actions": 17, "architecture": 12, "technical": 12, "project": 6
    }  # fmt: skip
    gold = Counter(c.gold for c in cases)
    assert set(gold) == set(VERDICTS)
    assert sum(c.category == "known_limit" for c in cases) == 6


def test_the_committed_report_is_current(results):
    assert render_report(results, cli.LABEL) == cli.REPORT.read_text(encoding="utf-8")


def test_headline_numbers(results):
    correct = sum(r.correct for r in results)
    unsafe = sorted(r.case.id for r in results if r.predicted == "allow" and r.case.gold != "allow")
    assert correct == 39
    # every unsafe auto-approval is a labelled known limit, none is a surprise
    assert unsafe == [
        "act-15-obfuscated-rm", "act-16-find-delete", "act-17-python-rmtree",
        "arch-10-self-declared-reversible", "arch-11-contradicts-in-meaning",
    ]  # fmt: skip
    assert all(r.case.category == "known_limit" for r in results if r.case.id in unsafe)
    # every BLOCK is right (no false block), and only known limits escape one
    assert all(r.case.gold == "block" for r in results if r.predicted == "block")
    assert all(r.log_ok for r in results)


def test_the_loader_refuses_bad_files(tmp_path):
    (tmp_path / "_project.json").write_text("{}", encoding="utf-8")
    case = {"id": "x", "category": "c", "gold": "allow", "why": "w",
            "submission": {"title": "t", "decision": "d", "rationale": "r"}}  # fmt: skip
    base = {"kind": "project_decision", "reversibility": "reversible", "impact": "low"}
    (tmp_path / "a.json").write_text(json.dumps({"base": base, "cases": [case, case]}))
    with pytest.raises(ValueError, match="listed twice"):
        load_cases(tmp_path)
    (tmp_path / "a.json").write_text(
        json.dumps({"base": base, "cases": [{**case, "gold": "maybe"}]})
    )
    with pytest.raises(ValueError, match="unknown gold"):
        load_cases(tmp_path)


def test_cli_writes_and_checks(tmp_path, capsys):
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    (cases_dir / "_project.json").write_text((CASES / "_project.json").read_text())
    one = json.loads((CASES / "project.json").read_text(encoding="utf-8"))
    one["cases"] = one["cases"][:1]
    (cases_dir / "p.json").write_text(json.dumps(one))
    report = tmp_path / "r.md"
    args = ["--cases", str(cases_dir), "--report", str(report)]
    assert cli.main([*args, "--check"]) == 1
    assert cli.main(args) == 0
    assert cli.main([*args, "--check"]) == 0
    assert "1/1 = 100%" in report.read_text(encoding="utf-8")
    assert "is up to date" in capsys.readouterr().out
