"""The four verdicts end to end in one audit database: stage artifacts stored, every trace
logged with a cited summary, the log verified, every audit replayed by the CLI catalog
from its trace alone, and an edited trace caught at its log entry."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import jsonschema
import pytest
from sqlalchemy import update
from sqlalchemy.exc import DatabaseError

from cli.catalog import pipeline_for
from core.contracts import AuditedDecision, VerdictCode, summary_problems
from core.contracts.export_schema import SCHEMA_DIR
from core.engine import SqlArtifactStore
from core.evidence import SqlEvidenceStore
from core.graph import GraphRepository
from core.ledger import LogReport, verify_log
from core.replay import ReplayReport, replay
from core.storage import Database
from core.storage import schema as t
from tests.kit import PLUGINS
from tests.kit.service import VERDICT_CASES, pipeline

LOGGED = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)


@dataclass(frozen=True)
class Outcome:
    results: dict[str, AuditedDecision]
    artifacts: int
    log: LogReport
    replays: tuple[ReplayReport, ...]
    trigger_refused: bool
    tampered: LogReport
    tampered_seq: int


def _tamper(path: Path, trace_id: str) -> bool:
    """Edit a stored trace as an attacker with file access would. Returns whether the
    append-only trigger refused the plain UPDATE first."""
    with Database.at(str(path)) as db:
        with db.engine.connect() as conn:
            text = conn.execute(t.traces.select().where(t.traces.c.trace_id == trace_id)).one().json
        forged = text.replace('"proposed_decision":"approve"', '"proposed_decision":"deny"')
        edit = update(t.traces).where(t.traces.c.trace_id == trace_id).values(json=forged)
        try:
            with db.engine.begin() as conn:
                conn.execute(edit)
            refused = False
        except DatabaseError:
            refused = True
        with db.engine.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER traces_no_update")
            conn.execute(edit)
    return refused


@pytest.fixture(scope="module")
def outcome(tmp_path_factory) -> Outcome:
    path = tmp_path_factory.mktemp("verdicts") / "audit.db"
    with Database.at(str(path)) as db:
        evidence = SqlEvidenceStore(db)
        repo = GraphRepository(db, clock=lambda: LOGGED)
        auditor = pipeline(evidence, artifacts=SqlArtifactStore(db))
        results = {}
        for case in VERDICT_CASES:
            result = auditor.audit(case.build(evidence))
            repo.save(result.trace)
            results[case.name] = result
        with db.engine.connect() as conn:
            artifacts = len(conn.execute(t.audit_artifacts.select()).all())
        log = verify_log(db)
        replays = []
        for trace_id in repo.trace_ids():
            trace = repo.load_trace(trace_id)
            replays.append(
                replay(trace, lambda s, tr=trace: pipeline_for(tr, s, db, plugins=PLUGINS))
            )
    victim = results["conflicting file, approve"].trace.trace_id
    copy = path.with_name("audit.tampered.db")
    shutil.copyfile(path, copy)
    refused = _tamper(copy, victim)
    with Database.at(str(copy)) as db:
        tampered = verify_log(db)
        seq = next(e.seq for e in GraphRepository(db).log.entries() if e.ref_id == victim)
    return Outcome(results, artifacts, log, tuple(replays), refused, tampered, seq)


@pytest.mark.parametrize("case", VERDICT_CASES, ids=lambda c: c.name)
def test_each_case_gets_its_verdict(outcome, case):
    assert outcome.results[case.name].verdict is case.expected


def test_all_four_verdict_codes_are_reached(outcome):
    assert {r.verdict for r in outcome.results.values()} == set(VerdictCode)


def test_a_denial_breaks_no_limit_but_the_forbidden_tool_still_blocks(outcome):
    deny = outcome.results["conflicting file, deny"].trace
    rule_of = {pr.id: pr.rule_id for pr in deny.policy_results}
    agreed = {
        rule_of[w.subject] for w in deny.verdict.warnings if w.code.value == "policy_deny_agreed"
    }
    violated = {rule_of[b.subject] for b in deny.verdict.blockers if b.code.value == "policy_deny"}
    assert agreed == {"rule_service.max_cost_share"}
    assert violated == {"rule_service.no_deep_scan"}


def test_every_summary_names_the_verdict_and_cites_the_trace_correctly(outcome):
    for r in outcome.results.values():
        s = r.trace.summary
        assert s is not None and s.generator == "template" and r.verdict.name in s.text
        assert summary_problems(s, r.trace) == []


def test_every_audited_decision_validates_against_the_published_schema(outcome):
    schema = json.loads((SCHEMA_DIR / "audited_decision.schema.json").read_text(encoding="utf-8"))
    for r in outcome.results.values():
        jsonschema.validate(json.loads(r.model_dump_json()), schema)


def test_artifacts_are_stored_for_every_audit(outcome):
    assert outcome.artifacts >= len(VERDICT_CASES) * 10


def test_the_log_verifies_and_every_audit_replays(outcome):
    assert outcome.log.ok and outcome.log.entries == len(VERDICT_CASES)
    assert len(outcome.replays) == len(VERDICT_CASES)
    assert all(r.identical for r in outcome.replays), [r.render() for r in outcome.replays]


def test_an_edited_trace_is_refused_then_caught_at_its_log_entry(outcome):
    assert outcome.trigger_refused
    assert not outcome.tampered.ok
    assert outcome.tampered.first_bad_seq == outcome.tampered_seq
