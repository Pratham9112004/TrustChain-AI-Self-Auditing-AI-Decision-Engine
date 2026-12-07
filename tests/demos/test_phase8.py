"""The Phase 8 demo: planted causes are recovered (acceptance), and the report is real."""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest

from demos import phase8_attribution as demo
from simulator.planted_loans import Plant

REPORTS = Path(__file__).resolve().parents[2] / "docs" / "reports"


@pytest.fixture(scope="module")
def short_run():
    """The same pre-registered checks on a shorter run (2 probes per cause)."""
    with demo.run(
        warmup=80, per_cause=2, hidden_warmup=100, degrade_at=40, aggregate_all=False
    ) as r:
        yield r


def test_acceptance_holds_on_a_shorter_run(short_run):
    assert demo.mismatches(short_run) == []
    assert {p.plant for p in short_run.planted} == set(Plant) - {Plant.NONE}
    assert not any(short_run.skipped.values())


def test_partial_production_loses_only_what_the_outcome_hides(short_run):
    recall = short_run.recall("production_partial")
    assert recall[Plant.MISSING_EVIDENCE] == 0.0
    assert all(v == 1.0 for k, v in recall.items() if k is not Plant.MISSING_EVIDENCE)


def test_mismatches_reports_misses():
    from collections import Counter

    from core.contracts import ErrorCategory

    run = demo.Phase8Run(
        planted=[
            demo.Planted("c1", "standard", Plant.POLICY_GAP, "trc_1", {"simulator_truth": None}),
            demo.Planted(
                "c2",
                "standard",
                Plant.BAD_EVIDENCE,
                "trc_2",
                {"simulator_truth": ErrorCategory.BAD_EVIDENCE},
            ),
        ],
        standard=None,  # type: ignore[arg-type]
        hidden=None,  # type: ignore[arg-type]
        aggregate=None,  # type: ignore[arg-type]
        aggregate_attributions=[],
        logs={},
        skipped={},
        warmup=0,
        degrade_at=None,
    )
    problems = demo.mismatches(run)
    assert any("accuracy 0.500" in p for p in problems)
    assert any("recall of policy_gap 0.000" in p for p in problems)
    assert run.confusion("simulator_truth")[Plant.POLICY_GAP] == Counter({"none": 1})


def test_report_files_are_well_formed(short_run, tmp_path):
    demo.write_report(short_run, tmp_path)
    rows = list(csv.DictReader(io.StringIO((tmp_path / "phase8" / "planted.csv").read_text())))
    assert len(rows) == len(short_run.planted) == 14
    assert set(rows[0]) == {"case_id", "world", "planted", "trace_id", *demo.MODES}
    md = (tmp_path / "phase8_attribution.md").read_text(encoding="utf-8")
    for heading in (
        "## Simulator truth vs production",
        "**Production approximation.**",
        "### Recommendations (never applied automatically)",
        "## Limits",
        "a smoke view",
    ):
        assert heading in md
    assert "**Passed.**" in md and "Logs: standard OK" in md


def test_main_prints_and_reports(tmp_path, capsys):
    code = demo.main(
        ["--warmup", "60", "--per-cause", "1", "--hidden-warmup", "80", "--planted-only",
         "--report", str(tmp_path)]
    )  # fmt: skip
    out = capsys.readouterr().out
    assert "simulator_truth: top-cause accuracy" in out and "wrote" in out
    assert code == (1 if "MISMATCH" in out else 0)


@pytest.mark.slow
def test_the_committed_report_is_what_the_full_run_produces(tmp_path):
    """Regenerates the 140-probe report (several minutes) so its numbers can't be edited."""
    with demo.run() as result:
        assert demo.mismatches(result) == []
    demo.write_report(result, tmp_path)
    for rel in ("phase8_attribution.md", "phase8/planted.csv"):
        fresh = (tmp_path / rel).read_text(encoding="utf-8")
        assert fresh == (REPORTS / rel).read_text(encoding="utf-8"), rel
