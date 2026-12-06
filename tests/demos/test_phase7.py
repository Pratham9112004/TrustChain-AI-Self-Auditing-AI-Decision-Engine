"""The Phase 7 demo: learning from outcomes over a longitudinal run (acceptance)."""

from __future__ import annotations

import csv
import io
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from core.storage import Database
from demos import phase7_learning as demo
from simulator.loan_world import LoanWorld

REPORTS = Path(__file__).resolve().parents[2] / "docs" / "reports"


@pytest.fixture(scope="module")
def short_run():
    """A shorter run with the same pre-registered checks: 300 cases, degrading at 150."""
    with Database() as db:
        return demo.run(db, n=300, world=LoanWorld(degrade_at=150))


def test_acceptance_holds_on_a_shorter_run(short_run):
    assert demo.mismatches(short_run) == []


def test_calibrated_values_are_prequential_and_appear_only_with_a_model(short_run):
    for row in short_run.rows:
        assert (row.calibrated is not None) == (row.method in ("platt", "isotonic"))
    assert short_run.rows[0].calibrated is None and short_run.rows[0].method == "none"


def test_the_degrading_source_falls_only_after_it_degrades(short_run):
    d = short_run.world.degrade_at
    bureau = [r.reliability[demo.DEGRADING] for r in short_run.rows]
    assert min(bureau[:d]) > 0.9
    assert bureau[-1] < bureau[d - 1] - 0.2


def test_acceptance_reports_each_failure():
    with Database() as db:
        tiny = demo.run(db, n=40, world=LoanWorld(degrade_at=400))
    problems = demo.mismatches(tiny, block=20)
    assert any("calibration methods" in p for p in problems)
    assert any("before the bureau degrades" in p for p in problems)


def test_report_files_are_well_formed(short_run, tmp_path):
    files = demo.write_report(short_run, tmp_path)
    assert {p.name for p in files} == {
        "longitudinal.csv", "blocks.csv", "calibration.svg", "reliability.svg",
        "phase7_learning.md",
    }  # fmt: skip
    rows = list(csv.DictReader(io.StringIO((tmp_path / "phase7" / "longitudinal.csv").read_text())))
    assert len(rows) == 300 and rows[0]["calibration_method"] == "none"
    for svg in ("calibration.svg", "reliability.svg"):
        root = ET.fromstring((tmp_path / "phase7" / svg).read_text(encoding="utf-8"))
        assert root.tag.endswith("svg") and root.get("role") == "img"
    md = (tmp_path / "phase7_learning.md").read_text(encoding="utf-8")
    assert "phase7/calibration.svg" in md and "api.credit_bureau" in md
    assert "reliability (posterior mean)" in demo.render(short_run)


def test_main_prints_and_reports(tmp_path, capsys):
    assert demo.main(["--cases", "40", "--report", str(tmp_path)]) == 1  # too short to pass
    out = capsys.readouterr().out
    assert "MISMATCH" in out and "wrote" in out


def _numbers_match(a: str, b: str) -> bool:
    ra, rb = list(csv.reader(io.StringIO(a))), list(csv.reader(io.StringIO(b)))
    if len(ra) != len(rb):
        return False
    for x, y in zip(ra, rb, strict=True):
        if len(x) != len(y):
            return False
        for u, v in zip(x, y, strict=True):
            try:
                if not math.isclose(float(u), float(v), abs_tol=1e-5):
                    return False
            except ValueError:
                if u != v:
                    return False
    return True


@pytest.mark.slow
def test_the_committed_report_is_what_the_full_run_produces(tmp_path):
    """Regenerates the 800-case report (a few minutes) so its numbers can't be edited by
    hand. CSVs are compared to 1e-5 (a last-bit libm difference across platforms is not
    a change); the rounded plots and report must match exactly."""
    with Database() as db:
        result = demo.run(db)
    assert demo.mismatches(result) == []
    demo.write_report(result, tmp_path)
    for name in ("longitudinal.csv", "blocks.csv"):
        fresh = (tmp_path / "phase7" / name).read_text(encoding="utf-8")
        committed = (REPORTS / "phase7" / name).read_text(encoding="utf-8")
        assert _numbers_match(fresh, committed), name
    for rel in ("phase7/calibration.svg", "phase7/reliability.svg", "phase7_learning.md"):
        fresh = (tmp_path / rel).read_text(encoding="utf-8")
        assert fresh == (REPORTS / rel).read_text(encoding="utf-8"), rel
