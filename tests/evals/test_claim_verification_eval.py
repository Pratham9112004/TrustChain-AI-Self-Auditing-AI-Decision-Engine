"""The labelled set loads correctly, the report is generated from it, and its numbers hold.

The 16 cases are the original claim-verification set translated into the test kit's two
decision kinds (ADR-050). The translation was checked claim by claim; the pinned
numbers below are the ones the original set gave, so a change to the verifier that
moves them shows up here.
"""

from __future__ import annotations

import json
from collections import Counter

import pytest

from core.contracts import VerificationStatus
from core.verification.pack import PackRegistry
from evals.claim_verification import __main__ as cli
from evals.claim_verification.dataset import _extract, build_case, load_cases
from evals.claim_verification.run import (
    LABELS,
    build_report,
    evaluate,
    free_text_for,
    render_report,
)
from tests.kit import KIT, PLUGINS

CASES_DIR = KIT / "eval_cases"
PACK_DIR = PLUGINS / "verification_packs"
LABEL = "tests/kit/eval_cases"


@pytest.fixture(scope="module")
def cases():
    return load_cases(CASES_DIR)


@pytest.fixture(scope="module")
def packs():
    return PackRegistry.from_dir(PACK_DIR)


@pytest.fixture(scope="module")
def report(cases, packs) -> str:
    return build_report(cases, packs, LABEL)


def test_the_labelled_set_has_the_planned_shape(cases):
    gold = Counter(g.gold for c in cases for g in c.gold)
    assert len(cases) == 16 and sum(gold.values()) == 65
    assert gold == {
        VerificationStatus.SUPPORTED: 40,
        VerificationStatus.CONTRADICTED: 15,
        VerificationStatus.UNSUPPORTED: 10,
    }
    assert Counter(c.domain for c in cases) == {"component": 9, "service": 7}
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


@pytest.mark.parametrize(
    ("mode", "headline", "matrix"),
    [
        (
            "mock",
            "Accuracy: **55/65 = 84.6%** (95% Wilson interval [74%, 91%]); macro-F1 80.0%.",
            {"supported": (34, 0, 6), "contradicted": (0, 13, 2), "unsupported": (0, 2, 8)},
        ),
        (
            "baseline",
            "Accuracy: **58/65 = 89.2%** (95% Wilson interval [79%, 95%]); macro-F1 84.8%.",
            {"supported": (37, 0, 3), "contradicted": (1, 13, 1), "unsupported": (0, 2, 8)},
        ),
    ],
)
def test_the_headline_numbers_are_pinned(cases, packs, report, mode, headline, matrix):
    run = evaluate(mode, cases, packs)
    assert {g: tuple(run.matrix[g][p] for p in LABELS) for g in LABELS} == matrix
    section = report.split(f"## Mode `{mode}`")[1]
    assert headline in section.split("### Confusion matrix")[0]
    assert (
        "Gold omissions 4, detected 4: true positives 4, false positives 0, "
        "false negatives 0; precision 100.0%, recall 100.0%."
    ) in section


def test_the_report_is_deterministic_and_names_its_inputs(cases, packs, report):
    assert build_report(cases, packs, LABEL) == report
    assert f"in `{LABEL}`" in report
    assert "- Claims: 65 (40 supported, 15 contradicted, 10 unsupported), domains: " in report
    assert "component 34, service 31; gold omissions: 4." in report


def test_the_report_has_every_section(report):
    for heading in (
        "# Claim verification, evaluated",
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


def test_planted_fabrications_are_never_supported_and_contradictions_never_supported(cases, packs):
    run = evaluate("mock", cases, packs)
    for c in run.claims:
        if c.gold != "supported":
            assert c.predicted != "supported", c
    assert run.predicted_omissions == run.gold_omissions


def test_a_run_with_no_errors_renders_none(cases, packs):
    clean = [c for c in cases if c.case_id == "CMP-E01"]
    text = render_report([evaluate("mock", clean, packs)], LABEL)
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
            "domain": "component",
            "task_kind": "adopt_component",
            "description": "empty",
            "records": [],
            "claims": [],
            "gold_omissions": [],
        }
    )
    assert c.proposal.rationale.text == "No claims." and c.gold == ()
    assert set(LABELS) == {s.value for s in VerificationStatus}


def test_cli_check_and_write(tmp_path, capsys, report):
    target = tmp_path / "reports" / "r.md"
    args = ["--cases", str(CASES_DIR), "--packs", str(PACK_DIR), "--report", str(target)]
    assert cli.main([*args, "--check"]) == 1  # missing counts as stale
    assert cli.main(args) == 0
    written = target.read_text(encoding="utf-8")
    assert written.split("## Mode")[1:] == report.split("## Mode")[1:]
    assert cli.main([*args, "--check"]) == 0
    target.write_text("edited by hand", encoding="utf-8")
    assert cli.main([*args, "--check"]) == 1
    out = capsys.readouterr().out
    assert "is stale" in out and "is up to date" in out and "wrote" in out


@pytest.mark.parametrize("flag", ["--cases", "--packs"])
def test_cli_rejects_a_missing_directory(tmp_path, capsys, flag):
    args = {"--cases": str(CASES_DIR), "--packs": str(PACK_DIR)}
    args[flag] = str(tmp_path / "nope")
    argv = [a for pair in args.items() for a in pair] + ["--report", str(tmp_path / "r.md")]
    assert cli.main(argv) == 2
    assert f"{flag}: no directory" in capsys.readouterr().err
