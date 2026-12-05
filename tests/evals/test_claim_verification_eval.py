"""The labelled set loads correctly, and the committed report is exactly a fresh run."""

from __future__ import annotations

import json
from collections import Counter

import pytest

from core.contracts import VerificationStatus
from evals.claim_verification import __main__ as cli
from evals.claim_verification import run as eval_run
from evals.claim_verification.dataset import CASES_DIR, _extract, build_case, load_cases
from evals.claim_verification.run import (
    LABELS,
    REPORT,
    build_report,
    evaluate,
    free_text_for,
    render_report,
)


@pytest.fixture(scope="module")
def cases():
    return load_cases()


@pytest.fixture(scope="module")
def report() -> str:
    return build_report()


def test_the_labelled_set_has_the_planned_shape(cases):
    gold = Counter(g.gold for c in cases for g in c.gold)
    assert len(cases) == 16 and sum(gold.values()) == 65
    assert gold == {
        VerificationStatus.SUPPORTED: 40,
        VerificationStatus.CONTRADICTED: 15,
        VerificationStatus.UNSUPPORTED: 10,
    }
    assert {c.domain for c in cases} == {"expense", "loan"}
    assert sum(len(c.gold_omissions) for c in cases) == 4


def test_every_case_cites_real_evidence_except_planted_ghosts(cases):
    ghosts = {
        ref["ghost"]
        for path in CASES_DIR.glob("*/*.json")
        for claim in json.loads(path.read_text(encoding="utf-8"))["claims"]
        for ref in claim.get("cites", [])
        if "ghost" in ref
    }
    assert ghosts  # the set does plant some
    for c in cases:
        for claim in c.proposal.claims:
            for e in claim.evidence_ids:
                found = c.store.get_evidence(e, c.case_id) is not None
                assert found != (e in ghosts), (c.case_id, claim.id, e)


def test_the_committed_report_matches_a_fresh_run(report):
    """Numbers in the report come from code: regenerate it after any change."""
    assert REPORT.read_text(encoding="utf-8") == report


def test_the_report_has_every_section(report):
    for heading in (
        "## Mode `mock`",
        "## Mode `baseline`",
        "### Confusion matrix",
        "### Per class",
        "### By layer and method",
        "### Recall per planted category",
        "### Omissions (Layer 3)",
        "### Misclassified claims",
        "## Limits",
    ):
        assert heading in report
    assert "{" not in report.split("## Limits")[1]  # every placeholder filled


def test_planted_fabrications_are_never_supported_and_contradictions_never_supported(cases):
    run = evaluate("mock", cases=cases)
    for c in run.claims:
        if c.gold != "supported":
            assert c.predicted != "supported", c
    assert run.predicted_omissions == run.gold_omissions


def test_a_run_with_no_errors_renders_none(cases):
    clean = [c for c in cases if c.case_id == "EXP-E01"]
    text = render_report([evaluate("mock", cases=clean)])
    assert "### Misclassified claims\n\nNone." in text


def test_unknown_modes_and_adapters_are_rejected():
    with pytest.raises(ValueError, match="unknown free-text mode"):
        free_text_for("oracle")
    with pytest.raises(ValueError, match="unknown adapter"):
        _extract({"adapter": "fax"}, "C-1")


def test_build_case_accepts_a_minimal_case():
    c = build_case(
        {
            "case_id": "X-1",
            "domain": "expense",
            "task_kind": "expense_reimbursement",
            "description": "empty",
            "records": [],
            "claims": [],
            "gold_omissions": [],
        }
    )
    assert c.proposal.rationale.text == "No claims." and c.gold == ()
    assert set(LABELS) == {s.value for s in VerificationStatus}


def test_cli_check_and_write(tmp_path, monkeypatch, capsys, report):
    target = tmp_path / "reports" / "r.md"
    monkeypatch.setattr(cli, "REPORT", target)
    monkeypatch.setattr(cli, "build_report", lambda: report)
    assert cli.main(["--check"]) == 1  # missing counts as stale
    assert cli.main([]) == 0 and target.read_text(encoding="utf-8") == report
    assert cli.main(["--check"]) == 0
    target.write_text("edited by hand", encoding="utf-8")
    assert cli.main(["--check"]) == 1
    out = capsys.readouterr().out
    assert "is stale" in out and "is up to date" in out and "wrote" in out
    assert eval_run.REPORT.name == "phase3_claim_verification.md"
