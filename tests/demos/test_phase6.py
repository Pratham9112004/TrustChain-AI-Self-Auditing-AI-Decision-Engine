"""The Phase 6 demo: four verdicts with cited summaries, log verification, tamper
detection and replay (the phase's acceptance criteria, end to end)."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from core.contracts import VerdictCode, summary_problems
from demos import phase6_verdict as demo

SCHEMAS = Path(__file__).resolve().parents[2] / "docs" / "schemas"


@pytest.fixture(scope="module")
def outcome(tmp_path_factory):
    return demo.execute(tmp_path_factory.mktemp("p6") / "audit.db")


def test_everything_comes_out_as_the_demo_says(outcome):
    assert demo.mismatches(outcome) == []


def test_all_four_verdict_codes_are_reached(outcome):
    assert {r.verdict for r in outcome.results.values()} == set(VerdictCode)


def test_every_summary_cites_the_trace_correctly(outcome):
    for r in outcome.results.values():
        assert summary_problems(r.trace.summary, r.trace) == []


def test_every_audited_decision_validates_against_the_published_schema(outcome):
    schema = json.loads((SCHEMAS / "audited_decision.schema.json").read_text(encoding="utf-8"))
    for r in outcome.results.values():
        jsonschema.validate(json.loads(r.model_dump_json()), schema)


def test_tamper_fails_verification_and_replay_passes(outcome):
    assert outcome.log.ok and outcome.log.entries == len(demo.CASES)
    assert outcome.trigger_refused
    assert not outcome.tampered.ok and outcome.tampered.first_bad_seq == outcome.tampered_seq
    assert all(r.identical for r in outcome.replays)


def test_artifacts_are_stored_for_every_audit(outcome):
    assert outcome.artifacts >= len(demo.CASES) * 10


def test_main_prints_the_report(capsys, tmp_path):
    assert demo.main(["--db", str(tmp_path / "kept.db")]) == 0
    out = capsys.readouterr().out
    assert "1. audit log OK: 5 entries" in out
    assert out.count(": IDENTICAL") == 5
    assert "refused (append-only)" in out and "first bad entry: seq" in out
    assert (tmp_path / "kept.db").exists() and (tmp_path / "kept.tampered.db").exists()


def test_main_refuses_to_overwrite_a_database(tmp_path):
    existing = tmp_path / "x.db"
    existing.write_bytes(b"")
    with pytest.raises(SystemExit, match="already exists"):
        demo.main(["--db", str(existing)])


def test_main_without_a_path_uses_a_temporary_file(capsys):
    assert demo.main([]) == 0
    assert "MISMATCH" not in capsys.readouterr().out
