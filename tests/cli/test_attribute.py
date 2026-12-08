"""``python -m cli attribute``: production-mode attribution from a database file."""

from __future__ import annotations

from pathlib import Path

import pytest

from cli.main import main
from core.attribution import AttributionStore
from core.contracts import ReferenceMode
from core.graph import GraphRepository
from core.ledger import verify_log
from core.storage import Database
from tests.feedback.builders import SETTINGS, WORLD, make_env, report
from tests.kit import PLUGINS

N = 30


@pytest.fixture(scope="module")
def judged_db(tmp_path_factory) -> Path:
    """A database file with N kit audits and their outcomes (learning moved the priors)."""
    path = tmp_path_factory.mktemp("attr") / "audit.db"
    with Database.at(str(path)) as db:
        env = make_env(db, SETTINGS)
        for i in range(N):
            result = env.audit(WORLD.case(i))
            env.loop.record(report(result.trace_id, WORLD.case(i)))
    return path


@pytest.fixture
def db_file(judged_db, tmp_path) -> Path:
    copy = tmp_path / "copy.db"
    copy.write_bytes(judged_db.read_bytes())
    return copy


def run(capsys, *argv) -> tuple[int, str]:
    code = main([str(a) for a in argv])
    return code, capsys.readouterr().out


def stored(path: Path):
    with Database.at(str(path)) as db:
        return AttributionStore(GraphRepository(db)).all(ReferenceMode.PRODUCTION)


def test_attribute_all_save_and_report(capsys, db_file):
    code, out = run(
        capsys, "attribute", "--db", db_file, "--plugins", PLUGINS, "--all", "--save", "--report"
    )
    assert code == 0, out
    assert "attributed" in out and "0 skipped" in out and "stored" in out
    assert "total regret" in out
    saved = stored(db_file)
    assert saved and all(f"{a.trace_id}: " in out for a in saved)
    with Database.at(str(db_file)) as db:
        assert verify_log(db).ok


def test_attribute_without_saving_stores_nothing(capsys, db_file):
    with Database.at(str(db_file)) as db:
        first = GraphRepository(db).trace_ids()[0]
    code, out = run(capsys, "attribute", "--db", db_file, "--plugins", PLUGINS, first)
    assert code == 0 and stored(db_file) == ()
    assert "stored" not in out


def test_verify_re_derives_stored_attributions(capsys, db_file):
    assert run(capsys, "attribute", "--db", db_file, "--plugins", PLUGINS, "--verify")[
        1
    ].startswith("no stored production attributions")
    run(capsys, "attribute", "--db", db_file, "--plugins", PLUGINS, "--all", "--save")
    code, out = run(capsys, "attribute", "--db", db_file, "--plugins", PLUGINS, "--verify")
    assert code == 0 and "DIFFERS" not in out and out.count("identical") == len(stored(db_file))
    # one more outcome: the stored ones were made on a shorter history
    with Database.at(str(db_file)) as db:
        env = make_env(db, SETTINGS)
        result = env.audit(WORLD.case(N))
        env.loop.record(report(result.trace_id, WORLD.case(N)))
    code, out = run(capsys, "attribute", "--db", db_file, "--plugins", PLUGINS, "--verify")
    assert code == 0 and "not comparable" in out


def test_verify_catches_a_changed_attribution(capsys, db_file):
    from sqlalchemy import update

    from core.storage import schema as t

    run(capsys, "attribute", "--db", db_file, "--plugins", PLUGINS, "--all", "--save")
    a = stored(db_file)[0]
    tampered = a.model_copy(
        update={"causes": tuple(c.model_copy(update={"explanation": "edited"}) for c in a.causes)}
    )
    with Database.at(str(db_file)) as db, db.engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER attributions_no_update")  # an attacker with the file
        conn.execute(
            update(t.attributions)
            .where(t.attributions.c.id == a.id)
            .values(json=tampered.model_dump_json())
        )
    code, out = run(capsys, "attribute", "--db", db_file, "--plugins", PLUGINS, "--verify")
    assert code == 1 and f"{a.id}: DIFFERS" in out
    assert run(capsys, "verify", "--db", db_file)[0] == 1  # and the log notices too


def test_attribute_needs_targets(capsys, db_file):
    code, out = run(capsys, "attribute", "--db", db_file, "--plugins", PLUGINS)
    assert code == 1 and "nothing to attribute" in out
    code, out = run(
        capsys, "attribute", "--db", db_file, "--plugins", PLUGINS, "trc_0000000000000000"
    )
    assert code == 1 and "skipped (the audit has no outcome yet)" in out
