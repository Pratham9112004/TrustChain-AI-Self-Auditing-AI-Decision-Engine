"""Phase 2 acceptance: print the graph for one proposal; trace any claim to raw evidence."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from core.evidence import SqlEvidenceStore
from core.graph import EdgeType, GraphRepository, RawStatus
from core.storage import Database
from demos import phase2_evidence as demo
from demos.mock_agent import GHOST_EVIDENCE, PHASE2_REFS, propose_from

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def run() -> demo.DemoRun:
    with Database() as db:
        return demo.run(db)


def test_four_adapters_feed_the_store(run):
    adapters = [x.adapter for x in run.extractions]
    assert adapters == ["text-document", "db-row", "api-response", "tool-output"]
    assert all(not run.registry.prior(x.source.source_type).is_default for x in run.extractions)


def test_every_agent_claim_traces_to_raw_evidence(run):
    """Acceptance: each resolvable citation ends in a re-read, hash-checked raw slice."""
    assert run.raw_ok
    by_id = {lin.claim_id: lin for lin in run.lineages}
    assert set(by_id) == {
        "clm_amount",
        "clm_fx_rate",
        "clm_amount_usd",
        "clm_manager_ok",
        "clm_within_budget",
    }
    for cid in ("clm_amount", "clm_fx_rate", "clm_manager_ok", "clm_amount_usd"):
        leaves = list(by_id[cid].leaves())
        assert leaves, cid
        assert all(leaf.raw.status is RawStatus.VERIFIED for leaf in leaves), cid
        assert all(leaf.source.reliability is not None for leaf in leaves), cid
    (ghost,) = by_id["clm_within_budget"].evidence
    assert ghost.evidence_id == GHOST_EVIDENCE and not ghost.resolved


def test_receipt_lineage_points_at_the_exact_characters(run):
    lin = next(lin for lin in run.lineages if lin.claim_id == "clm_amount")
    receipt = lin.evidence[0]
    span = receipt.span
    assert demo.RECEIPT[span.start : span.end] == "Total: 412.50 EUR"
    assert receipt.evidence.provenance.locator == "line=7"


def test_live_stance_edges_come_only_from_verified_claims(run):
    """Only claims the verifier settled get a stance edge; agent citations alone never do."""
    stance = {
        (d, a["edge_type"])
        for _, d, a in run.graph.edges(data=True)
        if a["edge_type"] in (EdgeType.SUPPORTS, EdgeType.CONTRADICTS)
    }
    assert stance == {("clm_amount", EdgeType.SUPPORTS), ("clm_fx_rate", EdgeType.SUPPORTS)}
    types = {a["edge_type"] for _, _, a in run.graph.edges(data=True)}
    assert EdgeType.CITES in types
    assert run.graph.has_edge("tc_fx", run.extractions[3].source.id, "produced")


def test_the_stored_index_matches_the_trace(run):
    assert run.index_ok


def test_the_audit_flags_the_ghost_citation(run):
    assert run.result.trace.unresolved_refs == (GHOST_EVIDENCE,)


def test_main_prints_every_section(capsys):
    assert demo.main([]) == 0
    out = capsys.readouterr().out
    for section in ("== 1. Ingestion", "== 2. Audit", "== 3. Evidence graph", "== 4. Lineage"):
        assert section in out
    assert "== 5. Evidence for / against" in out
    assert "VERIFIED -> 'Total: 412.50 EUR'" in out
    assert f"{GHOST_EVIDENCE}  NOT FOUND in this case" in out
    assert "re-reads from raw content: True" in out
    assert "== Example trace" not in out


def test_main_with_example_shows_real_stance_edges(capsys):
    assert demo.main(["--example", "--full"]) == 0
    out = capsys.readouterr().out
    assert "ev_bank_payroll --contradicts--> clm_income  (via cf_income)" in out
    assert "ev_paystub_salary --supports--> clm_income  (via cv_income)" in out
    assert "--step_output-->" in out


def test_main_json(capsys):
    assert demo.main(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["graph"]["case_id"] == "EXP-0002"


def test_main_keeps_the_database_file(tmp_path, capsys):
    path = tmp_path / "demo.db"
    assert demo.main(["--db", str(path)]) == 0
    capsys.readouterr()
    with Database.at(str(path)) as db:
        repo = GraphRepository(db)
        (trace_id,) = repo.trace_ids()
        assert repo.verify_index(trace_id)
        assert SqlEvidenceStore(db).get_raw(repo.load_trace(trace_id).sources[0].id) is not None
    assert demo.main(["--db", str(path)]) == 0  # re-running over the same file is idempotent


def test_main_fails_when_acceptance_fails(monkeypatch, capsys, run):
    monkeypatch.setattr(demo, "run", lambda db: replace(run, index_ok=False))
    assert demo.main([]) == 1
    assert demo.main(["--json"]) == 1
    monkeypatch.setattr(demo, "run", lambda db: replace(run, lineages=()))
    assert demo.main([]) == 1  # no evidence at all is not a pass
    capsys.readouterr()


def test_propose_from_needs_every_ref():
    with pytest.raises(KeyError, match="needs refs"):
        propose_from({k: "x" for k in PHASE2_REFS[:-1]})


def test_documented_command_runs_as_a_process():
    proc = subprocess.run(
        [sys.executable, "-m", "demos.phase2_evidence"],
        cwd=ROOT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Stored graph index matches the stored trace:        True" in proc.stdout
