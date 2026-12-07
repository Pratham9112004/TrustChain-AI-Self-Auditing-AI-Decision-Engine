"""The Phase 9 demo: three domains through one pipeline, via every integration surface.

A short run checks what does not need a long horizon (one pipeline, delayed outcomes,
integrity, attribution with nothing skipped, value added). The learning checks need the
full run's horizon; the slow test regenerates the committed report from it.
"""

from __future__ import annotations

import csv
import io
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from cli.main import main as cli_main
from core.attribution import AttributionEngine, AttributionRegistry
from core.contracts import Decision, Task, VerdictCode
from core.engine import InMemoryEvidenceStore
from demos import phase9_domains as demo
from demos.phase9.common import Deployment, SimReference
from demos.phase9.support_qa import SupportKit
from demos.phase9_report import PLUGIN_FILES, plugin_table, write_report
from sdk import HttpAuditor, InProcessAuditor, audited
from simulator.support_qa_world import SupportWorld

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "docs" / "reports"


@pytest.fixture(scope="module")
def short_run(tmp_path_factory):
    db_dir = tmp_path_factory.mktemp("phase9")
    with demo.run(60, degrade_at=30, replay_every=20, db_dir=db_dir) as r:
        yield r


def test_one_pipeline_audits_all_three_domains(short_run):
    r = short_run
    assert r.shared_stages
    assert [d.kit.task_kind for d in r.domains] == [
        "refund_request", "code_change_review", "support_answer",
    ]  # fmt: skip
    packs = set()
    for d in r.domains:
        assert len(d.versions) == 1
        auditor, policy, pack = next(iter(d.versions))
        assert auditor == r.auditor and policy.startswith(f"{d.name}@")
        assert pack is not None and pack.startswith(f"{d.name}@")
        packs.add(pack)
    assert len(packs) == 3
    assert not [p for p in demo.mismatches(r) if "traces name" in p or "stages" in p]


def test_outcomes_arrive_late_and_out_of_order(short_run):
    for d in short_run.domains:
        revealed = sorted((r for r in d.rows if r.revealed_at), key=lambda r: r.revealed_at)
        assert revealed, d.name
        order = [r.index for r in revealed]
        assert order != sorted(order), f"{d.name}: outcomes arrived in decision order"
        assert all(r.revealed_at - r.audited_at >= timedelta(days=1) for r in revealed)
        assert d.delays()["mean_pending"] > 1
    support = short_run.domain("support_qa")
    assert any(r.revealed_at is None for r in support.rows)  # partial feedback


def test_every_audit_is_logged_replayable_and_attributed(short_run):
    for d in short_run.domains:
        assert d.log is not None and d.log.ok
        assert d.replays and set(d.replays.values()) == {"identical"}
        for mode in demo.MODES:
            batch = d.attributions[mode]
            assert not batch.skipped, (d.name, mode, batch.skipped[:1])
        assert d.attributions["simulator_truth"].attributions, d.name


def test_the_auditor_adds_value_in_every_domain(short_run):
    for d in short_run.domains:
        audited_regret, unaudited = d.regret()
        assert audited_regret < unaudited, d.name
        c = d.outcome_counts()
        assert c["wrong_caught"] > 0 and c["judged"] == len(d.judged)


def test_summary_mentions_every_domain(short_run):
    text = demo.summary(short_run)
    for d in short_run.domains:
        assert f"[{d.name}] task {d.kit.task_kind}" in text
    assert "simulator_truth:" in text and "reliability (first degraded outcome -> end)" in text


def test_the_existing_cli_works_on_phase9_databases(short_run, capsys):
    for d in short_run.domains:
        path = str(d.dep.db.engine.url.database)
        assert cli_main(["verify", "--db", path]) == 0
        assert cli_main(["replay", "--db", path, d.rows[0].trace_id, d.rows[-1].trace_id]) == 0
        assert cli_main(["attribute", "--db", path, d.rows[-1].trace_id]) == 0
    out = capsys.readouterr().out
    assert "FAILED" not in out


# ---------------------------------------------------------------------- integration surfaces


def _first_proposals():
    """One proposal per domain, with the store and pipeline that can audit them."""
    store = InMemoryEvidenceStore()
    pipeline = demo.shared_pipeline(store, lambda: demo.START)
    out = []
    for kit in demo.kits(degrade_at=150):
        case = kit.case(0)
        xs = kit.ingest(case, demo.START)
        for x in xs:
            store.ingest(x)
        task = Task(kind=kit.task_kind, case_id=case.case_id)

        def agent(kit=kit, task=task, xs=xs, case=case):
            sources = [x.source for x in xs]
            evidence = [e for x in xs for e in x.evidence]
            return kit.agent_for(case).propose(task, sources, evidence, demo.START)

        out.append((kit, agent))
    return pipeline, out


def test_each_domain_agent_works_through_the_sdk_and_rest():
    pipeline, agents = _first_proposals()
    local = InProcessAuditor(pipeline.audit)
    with TestClient(create_app(pipeline)) as client:
        remote = HttpAuditor(client=client)
        for kit, agent in agents:
            direct = pipeline.audit(agent())
            via_sdk = audited(local)(agent)()
            via_rest = audited(remote)(agent)()
            assert via_sdk.trace.replay_view() == direct.trace.replay_view(), kit.name
            assert via_rest.trace.replay_view() == direct.trace.replay_view(), kit.name
            assert via_rest.trace.proposal.task.kind == kit.task_kind


# ---------------------------------------------------------------------- the abstraction fix


def test_a_wrong_answer_from_bad_evidence_is_blamed_on_the_evidence():
    """A RAG answer is right or wrong by what it says. An outdated manual makes the
    correct agent send a wrong warranty; re-run on the corrected manual, it answers
    right. Judged by its decision alone ("approve" again), the re-run would still count
    as wrong and the error would be noise; judged by content, it is the manual's."""
    world = SupportWorld()
    case = next(
        c
        for c in map(world.case, range(2000))
        if c.manual_months not in (None, c.product.warranty_months)
        and c.catalog is None
        and c.forum_months is None
        and c.reveal_after is not None
        and c.index % 5 != 4
    )
    clock = {"t": demo.START}
    store = InMemoryEvidenceStore()
    dep = Deployment.open(SupportKit(world), demo.shared_pipeline(store, lambda: clock["t"]),
                          store, lambda: clock["t"])  # fmt: skip
    try:
        trace = dep.audit(case, demo.START)
        assert trace.proposal.proposed_decision is Decision.APPROVE
        revealed = dep.reveal(case.case_id, demo.START + timedelta(days=3))
        assert revealed.record.proposal_correct is False
        engine = AttributionEngine(
            dep.loop, dep.pipeline_for, settings=AttributionRegistry.from_dir(demo.PLUGINS /
            "attribution"), reference=SimReference(dep), clock=lambda: clock["t"],
        )  # fmt: skip
        a = engine.attribute(trace.trace_id)
    finally:
        dep.db.close()
    assert a is not None and a.primary is not None and a.primary.value == "bad_evidence"
    proposal_causes = [c for c in a.causes if c.concern.value == "proposal"]
    assert [(c.category.value, c.source_type) for c in proposal_causes] == [
        ("bad_evidence", "kb.manual")
    ]
    fixed = [c for c in a.proposal_game.coalitions if c.players]
    assert fixed and all(c.proposal_correct is True for c in fixed)


# ---------------------------------------------------------------------- report


def test_the_readme_embeds_the_generated_plugin_table():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert plugin_table() in readme


def test_plugin_files_exist_and_core_names_no_domain():
    for files in PLUGIN_FILES.values():
        for f in files:
            assert (ROOT / f).is_file(), f
    words = ("refund", "code_review", "code_change", "support_qa", "support_answer", "warranty")
    for path in (ROOT / "core").rglob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        assert not [w for w in words if w in text], path


def test_report_files_are_well_formed(short_run, tmp_path):
    paths = write_report(short_run, tmp_path)
    assert [p.name for p in paths] == ["phase9_domains.md", "cases.csv"]
    rows = list(csv.DictReader(io.StringIO(paths[1].read_text(encoding="utf-8"))))
    assert len(rows) == 3 * 60
    assert {r["domain"] for r in rows} == {"refund", "code_review", "support_qa"}
    md = paths[0].read_text(encoding="utf-8")
    for heading in (
        "## What each plugin added",
        "## One pipeline",
        "## Results",
        "## Learning under delayed outcomes",
        "## Error attribution",
        "## Acceptance",
        "## Limits",
    ):
        assert heading in md
    assert plugin_table(short_run.degrade_at).strip() in md


def test_mismatches_reports_failures(short_run):
    d = short_run.domains[0]
    saved = (d.rows, d.log, d.replays, d.attributions)
    try:
        d.rows = [r for r in d.rows if r.verdict is not VerdictCode.BLOCK]
        d.replays = {"x": "diverged"}
        d.attributions = {}
        problems = demo.mismatches(short_run)
    finally:
        d.rows, d.log, d.replays, d.attributions = saved
    assert any("verdicts never reached" in p for p in problems)
    assert any("replays not identical" in p for p in problems)
    assert any("no simulator_truth attribution run" in p for p in problems)


def test_main_prints_and_exits_by_the_checks(tmp_path, capsys):
    code = demo.main(["--cases", "20", "--degrade-at", "10", "--no-attribution",
                      "--report", str(tmp_path)])  # fmt: skip
    out = capsys.readouterr().out
    assert "[support_qa] task support_answer" in out and "wrote" in out
    assert code == (1 if "MISMATCH" in out else 0)


@pytest.mark.slow
def test_the_committed_report_is_what_the_full_run_produces(tmp_path):
    """Regenerates the 300-case report (minutes) so its numbers can't be edited."""
    with demo.run() as result:
        assert demo.mismatches(result) == []
        write_report(result, tmp_path)
    for rel in ("phase9_domains.md", "phase9/cases.csv"):
        fresh = (tmp_path / rel).read_text(encoding="utf-8")
        assert fresh == (REPORTS / rel).read_text(encoding="utf-8"), rel


def test_database_dir_is_used(short_run):
    for d in short_run.domains:
        path = Path(str(d.dep.db.engine.url.database))
        assert path.name == f"{d.name}.db" and path.exists()
