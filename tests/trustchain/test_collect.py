"""The collector (ADR-058): the agent names what it read; the auditor re-reads it."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.contracts import CharSpan
from tests.trustchain.builders import QUOTE, clock, decision, make_project
from trustchain.collect import HEAD_CHUNK, MAX_EXCERPT, MAX_FILE_BYTES, Collector
from trustchain.config import Packs, ProjectPolicy
from trustchain.submission import Submission


@pytest.fixture
def collect(project):
    tick = clock()

    def run(sub: Submission, policy: ProjectPolicy | None = None):
        policy = policy or ProjectPolicy()
        vpack = Packs(policy).verification.for_task(sub.kind.value)
        return Collector(project, policy, vpack, tick).collect(
            sub, agent_id="agent", agent_version="1"
        )

    return run


def cites(*citations, **claim):
    return [{"statement": "s", "cites": list(citations), **claim}]


def by_type(collected):
    return {e.source.source_type: e for e in collected.extractions}


def evidence(collected, eid):
    return next(ev for e in collected.extractions for ev in e.evidence if ev.id == eid)


def test_a_found_quote_cites_the_whole_lines_around_it(collect):
    c = collect(decision())
    (claim,) = c.proposal.claims
    assert (claim.id, claim.field, claim.value) == ("clm_1q1", "cited.quote", QUOTE)
    (ev_id,) = claim.evidence_ids
    ev = evidence(c, ev_id)
    assert ev.content == QUOTE and ev.provenance.locator == "line=3"
    assert c.labels[ev_id] == "README.md line=3"
    assert c.proposal.evidence_refs == (ev_id,)
    assert c.problems == () and "README.md" in c.touched


def test_a_partial_quote_still_cites_whole_lines(collect):
    c = collect(decision(claims=cites({"kind": "file", "path": "README.md",
                                       "quote": "single small VM"})))  # fmt: skip
    assert evidence(c, c.proposal.claims[0].evidence_ids[0]).content == QUOTE


def test_a_misquote_cites_the_closest_passage(collect):
    c = collect(decision(claims=cites({"kind": "file", "path": "README.md",
                                       "quote": "The service may run on many VMs."})))  # fmt: skip
    ev = evidence(c, c.proposal.claims[0].evidence_ids[0])
    assert ev.content == QUOTE  # what the file really says there


def test_an_unreadable_file_is_cited_by_an_id_that_resolves_to_nothing(collect, project):
    (project / "bin.dat").write_bytes(b"\x00\x01binary")
    (project / "empty.md").write_text("  \n", encoding="utf-8")
    (project / "latin.txt").write_bytes("caf\xe9".encode("latin-1"))
    (project / "big.txt").write_text("x" * (MAX_FILE_BYTES + 1), encoding="utf-8")
    (project / "adir").mkdir()
    paths = ["missing.md", "../outside.md", "bin.dat", "empty.md", "latin.txt", "big.txt",
             "adir", ".trustchain/policy.yaml"]  # fmt: skip
    c = collect(decision(claims=cites(*({"kind": "file", "path": p} for p in paths))))
    reasons = " | ".join(c.problems)
    for why in ("does not exist", "is outside the project", "is binary", "is empty",
                "is not UTF-8 text", "is larger than", "is not a file",
                "is TrustChain's own state"):  # fmt: skip
        assert why in reasons
    (claim,) = c.proposal.claims
    assert claim.field == "claim.statement" and len(claim.evidence_ids) == len(paths)
    stored = {ev.id for e in c.extractions for ev in e.evidence}
    assert not set(claim.evidence_ids) & stored
    ghosts = c.proposal.context["unreadable_citations"]
    assert ghosts[claim.evidence_ids[0]] == "missing.md (does not exist)"


def test_citing_a_file_twice_reads_it_once(collect):
    c = collect(decision(claims=[
        *cites({"kind": "file", "path": "README.md", "quote": QUOTE}),
        *cites({"kind": "file", "path": "./README.md", "quote": "Budget: 50 EUR per month."}),
    ]))  # fmt: skip
    readmes = [e for e in c.extractions if e.source.uri == "README.md"]
    assert len(readmes) == 1 and len(readmes[0].evidence) == 2


def test_absolute_paths_inside_the_project_are_fine(collect, project):
    c = collect(decision(claims=cites({"kind": "file", "path": str(project / "README.md"),
                                       "quote": QUOTE})))  # fmt: skip
    assert c.problems == ()


def test_a_citation_without_a_quote_contributes_patterns_or_the_head(collect, project):
    (project / "notes.md").write_text("line\n" * 2000, encoding="utf-8")
    c = collect(decision(claims=cites({"kind": "file", "path": "notes.md"},
                                      {"kind": "file", "path": "pyproject.toml"})))  # fmt: skip
    (claim,) = c.proposal.claims
    assert claim.field == "claim.statement"
    notes = next(e for e in c.extractions if e.source.uri == "notes.md")
    assert 1 < len(notes.evidence) <= 6
    assert all(len(ev.content) <= HEAD_CHUNK for ev in notes.evidence)
    pyproject = by_type(c)["project.config.pyproject"]
    assert sorted(ev.content for ev in pyproject.evidence) == [
        'license = "MIT"',
        'requires-python = ">=3.11"',
    ]
    assert set(claim.evidence_ids) == {ev.id for ev in notes.evidence} | {
        ev.id for ev in pyproject.evidence
    }


def test_a_structured_claim_is_checkable_and_an_unknown_field_is_a_statement(collect):
    known = collect(decision(claims=cites({"kind": "file", "path": "pyproject.toml"},
                                          field="python.requires", value=">=3.9")))  # fmt: skip
    assert [c.id for c in known.proposal.claims] == ["clm_1f"]
    assert known.proposal.claims[0].value == ">=3.9"
    unknown = collect(decision(claims=cites(field="db.engine", value="sqlite")))
    assert [c.field for c in unknown.proposal.claims] == ["claim.statement"]
    assert "not a checkable field" in unknown.proposal.context["claims"][0]["note"]


def test_pasted_sources_are_recorded_under_self_reported_types(collect):
    c = collect(decision(claims=cites(
        {"kind": "web", "url": "https://sqlite.org/whentouse.html",
         "content": "SQLite works great as the database engine for most websites.",
         "quote": "SQLite works great"},
        {"kind": "command", "command": "python --version", "output": "Python 3.12.1"},
        {"kind": "user", "said": "Keep it simple, no servers."},
    )))  # fmt: skip
    types = by_type(c)
    assert {"web.page", "command.output", "user.statement"} <= set(types)
    assert types["web.page"].source.uri == "https://sqlite.org/whentouse.html"
    assert [cl.id for cl in c.proposal.claims] == ["clm_1q1"]
    assert c.labels[types["user.statement"].source.id] == "the user's words (as reported)"


def test_the_case_file_holds_requirements_config_and_the_declaration(collect):
    c = collect(decision())
    types = by_type(c)
    assert types["project.requirements"].source.uri in ("README.md", "docs/requirements.md")
    assert "project.config.pyproject" in types
    decl = types["agent.declaration"]
    values = {ev.provenance.span.pointer: ev.content for ev in decl.evidence}
    assert values == {"/alternatives_count": "1", "/risks_count": "1",
                      "/reversibility": '"reversible"', "/impact": '"medium"',
                      "/origin": '"declared"'}  # fmt: skip


def test_requirement_globs_come_from_the_policy(collect, project):
    (project / "SPEC.md").write_text("Spec: no servers.\n", encoding="utf-8")
    c = collect(decision(), ProjectPolicy(requirements=("SPEC.md",)))
    reqs = [e.source.uri for e in c.extractions if e.source.source_type == "project.requirements"]
    assert reqs == ["SPEC.md"]


def test_a_quote_spanning_too_much_text_is_reported_not_misjudged(collect, project):
    body = "alpha start\n" + "filler words here\n" * 400 + "omega end\n"
    (project / "long.md").write_text(body, encoding="utf-8")
    c = collect(decision(claims=cites({"kind": "file", "path": "long.md",
                                       "quote": "alpha start ... omega end"})))  # fmt: skip
    assert any(f"more than {MAX_EXCERPT}" in p for p in c.problems)
    assert [cl.field for cl in c.proposal.claims] == ["claim.statement"]


def test_a_single_huge_line_is_cut_to_an_excerpt(collect, project):
    (project / "min.js").write_text("var a=1; " * 2000 + "KEYWORD " + "var b=2; " * 2000)
    c = collect(decision(claims=cites({"kind": "file", "path": "min.js", "quote": "KEYWORD"})))
    ev = evidence(c, c.proposal.claims[0].evidence_ids[0])
    assert ev.content.startswith("KEYWORD") and len(ev.content) <= MAX_EXCERPT
    assert isinstance(ev.provenance.span, CharSpan)


def test_the_proposal_carries_the_declaration_and_action(collect):
    sub = decision(kind="risky_action", action={"tool": "Bash", "command": "rm -rf build",
                                                "paths": ["build"]})  # fmt: skip
    c = collect(sub)
    p = c.proposal
    assert p.task.kind == "risky_action" and p.task.case_id.startswith("D-")
    assert p.action.command == "rm -rf build" and p.action.workspace == p.action.cwd
    assert "build" in c.touched
    assert p.context["alternatives"][0]["option"] == "PostgreSQL"
    assert p.proposed_decision.value == "approve"


def test_each_submission_is_its_own_case(collect):
    assert collect(decision()).proposal.task.case_id != collect(decision()).proposal.task.case_id


@pytest.mark.parametrize(
    "bad, message",
    [
        ({"kind": "risky_action"}, "needs the action"),
        ({"claims": cites(field="python.requires")}, "give both field and value"),
        ({"reversibility": "maybe"}, "reversibility"),
    ],
)
def test_submissions_are_validated(bad, message):
    with pytest.raises(ValidationError, match=message):
        decision(**bad)


def test_a_project_without_config_files_still_collects(tmp_path):
    root = make_project(tmp_path / "p")
    (root / "pyproject.toml").unlink()
    policy = ProjectPolicy()
    vpack = Packs(policy).verification.for_task("technical_decision")
    c = Collector(root, policy, vpack, clock()).collect(decision(), agent_id="a",
                                                         agent_version="1")  # fmt: skip
    assert "project.config.pyproject" not in by_type(c)


# ---------------------------------------------------------------- captured command output


@pytest.fixture
def store():
    from core.ledger import CaptureStore
    from core.storage import Database

    with Database() as db:
        yield CaptureStore(db)


@pytest.fixture
def collect_captured(project, store):
    tick = clock()

    def run(sub: Submission):
        policy = ProjectPolicy()
        vpack = Packs(policy).verification.for_task(sub.kind.value)
        return Collector(project, policy, vpack, tick, captures=store).collect(
            sub, agent_id="agent", agent_version="1"
        )

    return run


def captured(store, command, output, *, call="t1", ago_hours=0.0):
    from datetime import timedelta

    from tests.ledger.test_captures import cap
    from tests.trustchain.builders import T0

    return store.append(cap(call, target=" ".join(command.split()), output=output,
                            at=T0 - timedelta(hours=ago_hours)))  # fmt: skip


def command_cite(command, **extra):
    return {"kind": "command", "command": command, **extra}


def test_a_captured_run_is_independent_evidence(collect_captured, store):
    c_ = captured(store, "pytest -q", "collected 12 items\n12 passed in 0.4s")
    c = collect_captured(decision(claims=cites(command_cite("pytest   -q", quote="12 passed"))))
    ext = by_type(c)["harness.command_output"]
    assert ext.source.uri == f"capture:{c_.id}"
    assert "captured by the claude_code.post_tool_use hook" in c.labels[ext.source.id]
    (claim,) = c.proposal.claims
    assert evidence(c, claim.evidence_ids[0]).content == "12 passed in 0.4s"
    assert c.notes == () and "evidence_notes" not in c.proposal.context


def test_the_captured_output_wins_over_what_the_agent_pasted(collect_captured, store):
    captured(store, "pytest", "1 failed, 11 passed")
    c = collect_captured(decision(claims=cites(
        command_cite("pytest", output="12 passed", quote="12 passed"))))  # fmt: skip
    assert "harness.command_output" in by_type(c) and "command.output" not in by_type(c)
    (note,) = c.notes
    assert "is not what the hook captured" in note
    assert c.proposal.context["evidence_notes"] == [note]


def test_a_command_that_prints_literals_stays_self_reported(collect_captured, store):
    captured(store, "pytest; echo 12 passed", "12 passed")
    c = collect_captured(decision(claims=cites(command_cite("pytest; echo 12 passed"))))
    types = by_type(c)
    assert "command.output" in types and "harness.command_output" not in types
    assert types["command.output"].source.uri.startswith("capture:")
    assert "counts as self-reported" in c.notes[0]


def test_an_old_or_missing_capture_is_not_used(collect_captured, store):
    captured(store, "pytest", "12 passed", ago_hours=25)
    c = collect_captured(decision(claims=cites(command_cite("pytest", output="12 passed"))))
    assert "command.output" in by_type(c) and "harness.command_output" not in by_type(c)
    c = collect_captured(decision(claims=cites(command_cite("make check"))))
    (claim,) = c.proposal.claims
    ghosts = c.proposal.context["unreadable_citations"]
    assert ghosts[claim.evidence_ids[0]] == (
        "command `make check` (was not captured when it ran, and no output was given)"
    )
    assert "was not captured" in c.problems[0]


def test_a_capture_cited_twice_is_one_source_and_truncation_is_shown(collect_captured, store):
    from core.contracts import MAX_CAPTURED_TEXT

    captured(store, "pytest", "12 passed\n" + "." * MAX_CAPTURED_TEXT)
    c = collect_captured(decision(claims=[
        {"statement": "a", "cites": [command_cite("pytest", quote="12 passed")]},
        {"statement": "b", "cites": [command_cite("pytest")]},
    ]))  # fmt: skip
    caps = [e for e in c.extractions if e.source.source_type == "harness.command_output"]
    assert len(caps) == 1
    assert c.labels[caps[0].source.id].endswith("(truncated)")


def test_without_a_capture_store_pasted_output_is_used(collect):
    c = collect(decision(claims=cites(command_cite("pytest", output="12 passed"))))
    assert "command.output" in by_type(c)
