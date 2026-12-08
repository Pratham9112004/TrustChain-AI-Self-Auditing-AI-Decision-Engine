"""`trustchain pending|approve|reject|audits ...` on a project, plus `verify` and `replay`
defaulting to the project's database (ADR-059/060)."""

from __future__ import annotations

import pytest

from cli.main import main
from core.verification.llm import MockLLM
from tests.trustchain.builders import decision, make_project, open_project
from trustchain.records import Status

PENDING = decision(kind="architecture_decision", reversibility="irreversible")


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return make_project(tmp_path / "proj")


def submit(project, *subs, **kw):
    with open_project(project, **kw) as tc:
        return [tc.submit(s).state.audit_id for s in subs]


def run(project, *argv, typed="", tty=True):
    asked: list[str] = []

    def ask(prompt):
        asked.append(prompt)
        return typed

    code = main([*argv, "--project", str(project)], ask=ask, interactive=lambda: tty)
    return code, asked


def status(project, audit_id):
    with open_project(project) as tc:
        return tc.state(audit_id).status


def test_pending_lists_what_waits_for_a_person(project, capsys):
    assert run(project, "pending")[0] == 0
    assert "No decision is waiting" in capsys.readouterr().out
    (pending, _) = submit(project, PENDING, decision(title="Allowed"))
    run(project, "pending")
    out = capsys.readouterr().out
    assert pending in out and "Allowed" not in out


def test_approve_needs_a_person_at_a_terminal(project, capsys):
    (audit_id,) = submit(project, PENDING)
    code, asked = run(project, "approve", audit_id, tty=False)
    assert code == 1 and asked == []
    assert "interactive terminal" in capsys.readouterr().err
    code, asked = run(project, "approve", audit_id, typed="wrong")
    assert code == 1 and audit_id[-6:] in asked[0]
    assert status(project, audit_id) is Status.PENDING


def test_approve_and_reject_with_confirmation(project, capsys):
    a, b = submit(project, PENDING, decision(kind="architecture_decision", impact="high",
                                              title="B"))  # fmt: skip
    assert run(project, "approve", a, "--note", "ok", typed=a[-6:])[0] == 0
    assert run(project, "reject", b[:10], typed=b[-6:])[0] == 0
    assert (status(project, a), status(project, b)) == (Status.APPROVED, Status.REJECTED)
    assert "approved by" in capsys.readouterr().out
    assert run(project, "approve", a, typed=a[-6:])[0] == 1  # not pending any more
    assert "not pending" in capsys.readouterr().err


def test_unknown_audit_is_an_error(project, capsys):
    assert run(project, "approve", "trc_nope")[0] == 1
    assert "is not an audit" in capsys.readouterr().err


def test_audits_list_show_share_unshare(project, capsys):
    shared, private = submit(project, decision(), decision(confidential=True, title="Secret"))
    assert run(project, "audits", "list")[0] == 0
    out = capsys.readouterr().out
    assert shared in out and private in out
    run(project, "audits", "list", "--status", "pending")
    assert capsys.readouterr().out.strip() == "No audits."
    run(project, "audits", "show", shared)
    assert capsys.readouterr().out.startswith("# Use SQLite for the ledger")

    assert run(project, "audits", "share", private, tty=False)[0] == 1
    assert run(project, "audits", "share", private, typed=private[-6:])[0] == 0
    assert (project / ".trustchain/audits/shared" / f"{private}.md").exists()
    assert not (project / ".trustchain/audits/private" / f"{private}.md").exists()
    assert run(project, "audits", "share", private)[0] == 0
    assert "already shared" in capsys.readouterr().out
    assert run(project, "audits", "share", shared)[0] == 0  # shared already

    assert run(project, "audits", "unshare", shared, "--reason", "client data")[0] == 0
    assert (project / ".trustchain/audits/private" / f"{shared}.md").exists()


def test_share_asks_for_confirmation(project):
    (private,) = submit(project, decision(confidential=True))
    assert run(project, "audits", "share", private, typed="nope")[0] == 1


def test_show_and_rebuild_render_missing_records(project, capsys):
    (audit_id,) = submit(project, decision())
    (project / ".trustchain/audits/shared" / f"{audit_id}.md").unlink()
    run(project, "audits", "show", audit_id)
    assert audit_id in capsys.readouterr().out
    assert run(project, "audits", "rebuild")[0] == 0
    assert "Rendered 1 audit record(s)." in capsys.readouterr().out


def test_verify_and_replay_default_to_the_project(project, capsys):
    ids = submit(project, decision(), PENDING)
    assert main(["verify", "--project", str(project)]) == 0
    assert main(["replay", "--project", str(project), *ids]) == 0
    assert capsys.readouterr().out.count("IDENTICAL") == 2


def test_replay_rebuilds_the_reviewer_from_the_cache(project, capsys):
    llm = MockLLM(default={"findings": []}, key_tag="proposal")
    (audit_id,) = submit(project, decision(), llm=llm)
    assert main(["replay", "--project", str(project), audit_id]) == 0
    assert "IDENTICAL" in capsys.readouterr().out


def test_a_bad_policy_file_is_reported(project, capsys):
    (project / ".trustchain").mkdir(exist_ok=True)
    (project / ".trustchain/policy.yaml").write_text("packs: {nope: {}}\n", encoding="utf-8")
    assert run(project, "pending")[0] == 1
    assert "no built-in pack named nope" in capsys.readouterr().err


# ---------------------------------------------------------------- outcomes (ADR-067)


def test_a_persons_outcome_is_confirmed_and_learned_from(project, capsys):
    (audit_id,) = submit(project, decision())
    code, asked = run(project, "outcome", audit_id, "reverted", "--note", "too slow",
                      "--fact", "python.requires=>=3.12", typed=audit_id[-6:])  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0 and audit_id[-6:] in asked[0]
    assert "revealed {'python.requires': '>=3.12'}" in out
    assert f"{audit_id}: outcome reverted learned from (`fb_" in out
    with open_project(project) as tc:
        (o,) = tc.state(audit_id).outcomes
        assert (o.status.value, o.reported_by.value, o.note) == ("reverted", "user", "too slow")
        assert len(tc.learning.records()) == 1


def test_an_outcome_needs_a_person_at_a_terminal(project, capsys):
    (audit_id,) = submit(project, decision())
    assert run(project, "outcome", audit_id, "held_up", tty=False)[0] == 1
    assert run(project, "outcome", audit_id, "held_up", typed="no")[0] == 1
    with open_project(project) as tc:
        assert tc.state(audit_id).outcomes == ()


@pytest.mark.parametrize(
    ("fact", "message"),
    [("nofield", "expected FIELD=VALUE"), ("=1", "expected FIELD=VALUE"),
     ("a.b=[1]", "must be a single value"), ("Bad Key=1", "can't be learned from")],
)  # fmt: skip
def test_bad_facts_are_refused(project, capsys, fact, message):
    (audit_id,) = submit(project, decision())
    assert run(project, "outcome", audit_id, "held_up", "--fact", fact,
               typed=audit_id[-6:])[0] == 1  # fmt: skip
    assert message in capsys.readouterr().err


def test_fact_values_are_read_as_json_when_they_parse():
    from cli.project import _fact

    assert _fact("a.b=3") == ("a.b", 3)
    assert _fact(" a.b =true") == ("a.b", True)
    assert _fact("a.b=x=y") == ("a.b", "x=y")


def test_attribute_defaults_to_the_project(project, capsys):
    (audit_id,) = submit(project, decision())
    with open_project(project) as tc:
        from core.contracts import OutcomeReporter, OutcomeStatus

        tc.report_outcome(audit_id, OutcomeStatus.REVERTED, reported_by=OutcomeReporter.USER)
    code, _ = run(project, "attribute", "--all", "--save", "--report")
    out = capsys.readouterr().out
    assert code == 0, out
    assert f"{audit_id}: " in out and "1 attributed" in out and "1 stored" in out
    assert "total regret" in out
    assert run(project, "attribute", "--verify")[0] == 0
    assert "identical" in capsys.readouterr().out
    assert run(project, "verify")[0] == 0
