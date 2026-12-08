"""``python -m cli``: verify the audit log and replay stored audits from a database file."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import update

from cli.catalog import parse_llm_tag, pipeline_for
from cli.main import main
from core.engine import InMemoryEvidenceStore, default_pipeline
from core.evidence import SqlEvidenceStore
from core.graph import GraphRepository
from core.replay import trace_store
from core.storage import Database
from core.storage import schema as t
from core.verification.llm import CachedLLM, LLMEntailmentVerifier, SqlLLMCache
from tests.kit import PLUGINS, packs, service
from tests.kit import component as planted

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def audit_db(tmp_path_factory) -> Path:
    """A database file with: two kit audits of the clean service file whose evidence is in
    its evidence store, and the planted-claims audit whose LLM answers are in its LLM cache."""
    path = tmp_path_factory.mktemp("cli") / "audit.db"
    with Database.at(str(path)) as db:
        repo = GraphRepository(db)
        evidence = SqlEvidenceStore(db)
        p = service.clean_file(evidence)
        repo.save(service.pipeline(evidence).audit(p).trace)
        repo.save(service.pipeline(evidence, priors_on=False).audit(p).trace)

        store = InMemoryEvidenceStore()  # this audit's evidence stays out of the db
        records = planted.ingest(store)
        quote = records["quote"]
        scripted = planted.scripted_llm(quote.by_content("Purpose:"), quote.by_content("Note:"))
        llm = CachedLLM(scripted, SqlLLMCache(db))
        pipe = default_pipeline(store, packs=packs(), free_text=LLMEntailmentVerifier(llm))
        repo.save(pipe.audit(planted.propose_planted(records)).trace)
    return path


@pytest.fixture
def db_file(audit_db, tmp_path) -> Path:
    """A private copy, so a test may tamper with it."""
    copy = tmp_path / "copy.db"
    copy.write_bytes(audit_db.read_bytes())
    return copy


def run(capsys, *argv) -> tuple[int, str, str]:
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def ids(path: Path) -> tuple[str, ...]:
    with Database.at(str(path)) as db:
        return GraphRepository(db).trace_ids()


# ---------------------------------------------------------------- verify


def test_verify_ok(capsys, db_file):
    code, out, _ = run(capsys, "verify", "--db", db_file)
    assert code == 0 and out.startswith("audit log OK: 3 entries, head sha256:")


def test_verify_with_the_current_head(capsys, db_file):
    with Database.at(str(db_file)) as db:
        head = GraphRepository(db).log.head()
    code, out, _ = run(capsys, "verify", "--db", db_file, "--expect-head", head)
    assert code == 0 and "anchor found at seq 3" in out
    code, out, _ = run(capsys, "verify", "--db", db_file, "--expect-head", "sha256:" + "f" * 64)
    assert code == 1 and "is not in the chain" in out


def _tamper(db_file, trace_id: str, old: str, new: str) -> None:
    with Database.at(str(db_file)) as db, db.engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER traces_no_update")
        text = conn.execute(t.traces.select().where(t.traces.c.trace_id == trace_id)).first().json
        assert old in text
        conn.execute(
            update(t.traces)
            .where(t.traces.c.trace_id == trace_id)
            .values(json=text.replace(old, new, 1))
        )


def test_verify_fails_on_a_tampered_trace(capsys, db_file):
    """An edit to the embedded proposal breaks the trace's own proposal hash."""
    first = ids(db_file)[0]
    _tamper(db_file, first, '"agent_version":"0.4.0"', '"agent_version":"0.4.1"')
    code, out, _ = run(capsys, "verify", "--db", db_file)
    assert code == 1 and "audit log FAILED" in out and "changed after it was logged" in out
    # and the edited trace can't be replayed either
    code, out, _ = run(capsys, "replay", "--db", db_file, "--plugins", PLUGINS, first)
    assert code == 1 and "the stored trace is invalid" in out


def test_an_edited_rule_snapshot_fails_verify_and_diverges_on_replay(capsys, db_file):
    """The rule snapshot is not covered by a trace-internal hash; the log and replay catch
    an edit to it (the replay re-evaluates the shipped rule and differs)."""
    first = ids(db_file)[0]
    _tamper(db_file, first, "0.43", "0.99")
    code, out, _ = run(capsys, "verify", "--db", db_file)
    assert code == 1 and "changed after it was logged" in out
    code, out, _ = run(capsys, "replay", "--db", db_file, "--plugins", PLUGINS, first)
    assert code == 1 and "DIVERGED" in out and "policy_rules" in out


def test_a_missing_database_is_a_usage_error(capsys, tmp_path):
    code, out, err = run(capsys, "verify", "--db", tmp_path / "nope.db")
    assert code == 2 and out == "" and "no database file" in err
    assert not (tmp_path / "nope.db").exists()  # not created by accident


def test_a_command_is_required(capsys):
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2


# ---------------------------------------------------------------- replay


def test_replay_one(capsys, db_file):
    trace_id = ids(db_file)[0]
    code, out, _ = run(capsys, "replay", "--db", db_file, "--plugins", PLUGINS, trace_id)
    assert code == 0 and out.strip() == f"replay of {trace_id}: IDENTICAL"


def test_replay_all_including_the_llm_audit(capsys, db_file):
    code, out, _ = run(capsys, "replay", "--db", db_file, "--plugins", PLUGINS, "--all")
    assert code == 0, out
    assert out.count(": IDENTICAL") == 3


def test_replay_against_the_live_evidence_store(capsys, db_file):
    """The service audits' evidence is in the database; the planted-claims audit's isn't,
    so a replay against the live store diverges for it, and only for it."""
    code, out, _ = run(
        capsys, "replay", "--db", db_file, "--plugins", PLUGINS, "--all", "--live-store"
    )
    assert code == 1
    assert out.count(": IDENTICAL") == 2 and out.count(": DIVERGED") == 1
    assert "first divergent stage: resolve_references" in out


def test_replay_an_unknown_trace(capsys, db_file):
    code, out, _ = run(capsys, "replay", "--db", db_file, "trc_0000000000000000")
    assert code == 1 and "no stored trace trc_0000000000000000" in out


def test_replay_nothing(capsys, tmp_path):
    empty = tmp_path / "empty.db"
    with Database.at(str(empty)):
        pass
    code, out, _ = run(capsys, "replay", "--db", empty, "--all")
    assert code == 1 and "nothing to replay" in out


def test_replay_without_the_cached_llm_answers_fails(capsys, db_file):
    with Database.at(str(db_file)) as db, db.engine.begin() as conn:
        conn.execute(t.llm_cache.delete())
    code, out, _ = run(capsys, "replay", "--db", db_file, "--plugins", PLUGINS, "--all")
    assert code == 1 and out.count(": IDENTICAL") == 2 and "LLMCacheMiss" in out


# ---------------------------------------------------------------- the catalog


def test_the_catalog_rebuilds_the_recorded_versions(db_file):
    with Database.at(str(db_file)) as db:
        repo = GraphRepository(db)
        for trace_id in repo.trace_ids():
            trace = repo.load_trace(trace_id)
            pipe = pipeline_for(trace, trace_store(trace), db, plugins=PLUGINS)
            assert pipe.versions_for(trace.proposal.task.kind) == trace.component_versions


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("mock:mock-llm-1@entail_v1", ("mock", "mock-llm-1")),
        ("anthropic:claude-x@v1@v2", ("anthropic", "claude-x@v1")),
    ],
)
def test_parse_llm_tag(tag, expected):
    assert parse_llm_tag(tag) == expected


@pytest.mark.parametrize("tag", ["nocolon", ":model@p", "prov:@p"])
def test_parse_llm_tag_refuses_junk(tag):
    with pytest.raises(ValueError, match="not an LLM component tag"):
        parse_llm_tag(tag)


def test_python_dash_m_cli(db_file):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    out = subprocess.run(
        [sys.executable, "-m", "cli", "verify", "--db", str(db_file)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.startswith("audit log OK")


# ---------------------------------------------------------------- --plugins


def test_replay_needs_the_plugins_that_audited_it(capsys, db_file):
    """The shipped plugins directory holds no kit packs: the recorded versions can't be
    rebuilt, and the replay says which component is missing instead of guessing."""
    trace_id = ids(db_file)[0]
    code, out, _ = run(capsys, "replay", "--db", db_file, trace_id)
    assert code == 1 and "VERSION_MISMATCH" in out


def test_a_missing_plugins_directory_is_a_usage_error(capsys, db_file, tmp_path):
    code, out, err = run(capsys, "replay", "--db", db_file, "--plugins", tmp_path / "nope", "--all")
    assert code == 2 and out == "" and "no plugins directory" in err
