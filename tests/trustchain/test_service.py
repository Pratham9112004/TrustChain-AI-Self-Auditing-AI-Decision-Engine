"""The service (ADR-058/059): every audit, whatever its verdict, gets a readable record and
its JSON trace, listed in its folder's INDEX.md; status is a fold over logged events."""

from __future__ import annotations

import json
import subprocess

import pytest

from core.contracts import (
    ApprovalChannel,
    AuditTrace,
    HumanChoice,
    OutcomeReporter,
    OutcomeStatus,
    Visibility,
    VisibilityActor,
)
from core.verification.llm import MockLLM
from tests.trustchain.builders import action, decision, open_project
from trustchain.records import Status
from trustchain.service import TrustChainError, may_proceed, verdict_line

MISQUOTE = [
    {
        "statement": "s",
        "cites": [
            {"kind": "file", "path": "README.md", "quote": "The service may run on many VMs."}
        ],
    }
]
WRONG_PYTHON = [
    {
        "statement": "s",
        "field": "python.requires",
        "value": ">=3.9",
        "cites": [{"kind": "file", "path": "pyproject.toml"}],
    }
]


def check_records(tc, state):
    """The audit's .md and .json exist in its folder only, match the stored trace, and
    its folder's INDEX.md lists it."""
    folder = tc.paths.folder(state.visibility)
    other = tc.paths.private if folder == tc.paths.shared else tc.paths.shared
    md, js = folder / f"{state.audit_id}.md", folder / f"{state.audit_id}.json"
    assert md.exists() and js.exists()
    assert not (other / f"{state.audit_id}.md").exists()
    record = json.loads(js.read_text(encoding="utf-8"))
    assert AuditTrace.model_validate(record["trace"]) == tc.repo.load_trace(state.audit_id)
    assert record["status"] == state.status.value
    assert len(record["events"]) == len(state.events)
    text = md.read_text(encoding="utf-8")
    assert state.audit_id in text and state.trace.verdict.code.value.upper() in text
    assert f"[{state.audit_id}]({state.audit_id}.md)" in (folder / "INDEX.md").read_text(
        encoding="utf-8"
    )
    return text


@pytest.mark.parametrize(
    "sub, verdict, status",
    [
        (decision(), "allow", "approved"),
        (decision(claims=MISQUOTE), "block", "blocked"),
        (decision(claims=WRONG_PYTHON), "block", "blocked"),
        (
            decision(kind="architecture_decision", reversibility="irreversible"),
            "escalate_to_human",
            "pending",
        ),
        (decision(alternatives=[]), "allow_with_warnings", "pending"),
        (action("rm -rf /"), "block", "blocked"),
        (action("ls -la"), "allow", "approved"),
        (action("git push --force origin main"), "escalate_to_human", "pending"),
    ],
)
def test_every_verdict_gets_its_records(tc, sub, verdict, status):
    res = tc.submit(sub)
    s = res.state
    assert (s.trace.verdict.code.value, s.status.value) == (verdict, status)
    assert may_proceed(s) is (status == "approved")
    assert s.decided_by == ("auto" if status == "approved" else None)
    text = check_records(tc, s)
    assert res.record == f".trustchain/audits/{s.visibility.value}/{s.audit_id}.md"
    if verdict == "block":
        assert res.corrections and res.corrections[0].severity.value == "must_fix"
        assert "## Corrections" in text
    assert tc.verify()


def test_the_record_shows_the_whole_audit_trail(tc):
    s = tc.submit(decision(claims=MISQUOTE)).state
    text = (tc.paths.shared / f"{s.audit_id}.md").read_text(encoding="utf-8")
    for section in (
        "## Decision",
        "**Alternatives considered**",
        "**Risks named**",
        "## Verdict",
        "uncalibrated heuristic",
        "## Corrections",
        "## Claims and evidence",
        "**Evidence the auditor read**",
        "README.md line=3",
        "## Policy",
        "**FAIL**",
        "## Reasoning path",
        "## Integrity",
    ):
        assert section in text, section


def test_a_person_approves_or_rejects_a_pending_decision(tc):
    a = tc.submit(decision(kind="architecture_decision", reversibility="irreversible")).state
    b = tc.submit(decision(kind="architecture_decision", impact="high", title="Other")).state
    assert {s.audit_id for s in tc.pending()} == {a.audit_id, b.audit_id}
    a = tc.decide(
        a.audit_id, HumanChoice.APPROVE, channel=ApprovalChannel.CLI, actor="dev", note="fine"
    )
    assert (a.status, a.decided_by) == (Status.APPROVED, "dev via cli") and may_proceed(a)
    b = tc.decide(b.audit_id[:12], HumanChoice.REJECT, channel=ApprovalChannel.CLI, actor="dev")
    assert b.status is Status.REJECTED and not may_proceed(b)
    assert "rejected by dev via cli" in check_records(tc, b)
    assert "approved by dev via cli: fine" in check_records(tc, a)
    with pytest.raises(TrustChainError, match="approved, not pending"):
        tc.decide(a.audit_id, HumanChoice.REJECT, channel=ApprovalChannel.CLI, actor="x")
    assert tc.verify()


def test_a_blocked_decision_is_revised_and_superseded(tc):
    old = tc.submit(decision(claims=MISQUOTE)).state
    new = tc.submit(decision(revises=old.audit_id[:10])).state
    assert new.status is Status.APPROVED and new.revises == old.audit_id
    old = tc.state(old.audit_id)
    assert (old.status, old.superseded_by) == (Status.SUPERSEDED, new.audit_id)
    assert f"**Superseded by** `{new.audit_id}`" in check_records(tc, old)
    assert f"**Revises** `{old.audit_id}`" in check_records(tc, new)
    with pytest.raises(TrustChainError, match="only a pending, blocked or rejected"):
        tc.submit(decision(revises=new.audit_id))


def test_an_approved_decision_stays_approved_when_revised(tc):
    """Revising an approved decision is refused, and a fold never un-approves one."""
    s = tc.submit(decision()).state
    with pytest.raises(TrustChainError):
        tc.submit(decision(revises=s.audit_id))


def test_unknown_and_ambiguous_ids(tc, monkeypatch):
    tc.submit(decision())
    first = tc.repo.trace_ids()[0]
    assert tc.state(first[:9]).audit_id == first
    for bad in ("trc_nope", first[:7]):  # unknown; a prefix shorter than 8 characters
        with pytest.raises(TrustChainError, match="is not an audit"):
            tc.state(bad)
    monkeypatch.setattr(tc.repo, "trace_ids", lambda: ("trc_abcd1111", "trc_abcd2222"))
    with pytest.raises(TrustChainError, match="matches several"):
        tc.resolve("trc_abcd")


def test_only_a_person_shares_a_record(tc):
    s = tc.submit(decision(confidential=True)).state
    assert s.visibility is Visibility.PRIVATE
    check_records(tc, s)
    with pytest.raises(TrustChainError, match="only a person"):
        tc.set_visibility(s.audit_id, Visibility.SHARED, actor=VisibilityActor.AGENT, reason="r")
    s = tc.set_visibility(s.audit_id, Visibility.SHARED, actor=VisibilityActor.USER, reason="ok")
    assert s.visibility is Visibility.SHARED
    check_records(tc, s)  # moved: both files, and the other folder's copy is gone
    again = tc.set_visibility(
        s.audit_id, Visibility.SHARED, actor=VisibilityActor.USER, reason="ok"
    )
    assert again.events == s.events  # a no-op is not logged
    s = tc.set_visibility(s.audit_id, Visibility.PRIVATE, actor=VisibilityActor.AGENT, reason="x")
    check_records(tc, s)
    assert [e.body.kind for e in s.events] == ["visibility"] * 3
    assert tc.verify()


def test_private_records_are_never_committed(tc, project):
    s = tc.submit(decision(confidential=True)).state
    shared = tc.submit(decision(title="Shared one")).state
    if subprocess.run(["git", "--version"], capture_output=True).returncode != 0:
        pytest.skip("git is not installed")  # pragma: no cover
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    out = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=project,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert s.audit_id not in out and "audit.db" not in out
    assert f"audits/shared/{shared.audit_id}.md" in out


def test_outcomes_are_recorded_after_the_verdict(tc):
    s = tc.submit(decision()).state
    receipt = tc.report_outcome(
        s.audit_id,
        OutcomeStatus.REVERTED,
        reported_by=OutcomeReporter.AGENT,
        note="broke the build",
    )
    s = receipt.state
    assert s.outcomes[0].status is OutcomeStatus.REVERTED and s.status is Status.APPROVED
    assert not receipt.learned and "only a person's report" in receipt.why
    assert tc.learning.records() == ()
    assert "outcome reported by the agent: reverted (broke the build)" in check_records(tc, s)


def test_records_can_be_rebuilt_from_the_database(tc):
    a = tc.submit(decision()).state
    b = tc.submit(decision(confidential=True)).state
    for folder in (tc.paths.shared, tc.paths.private):
        for f in folder.iterdir():
            f.unlink()
    assert tc.rebuild_records() == 2
    check_records(tc, a)
    check_records(tc, b)


def test_unreadable_citations_are_reported(tc):
    res = tc.submit(
        decision(claims=[{"statement": "s", "cites": [{"kind": "file", "path": "gone.md"}]}])
    )
    assert res.notes == ("could not read gone.md does not exist",)
    assert res.state.visibility is Visibility.PRIVATE
    assert "gone.md (does not exist)" in res.corrections[0].instruction


def test_an_llm_verifies_free_text_reviews_and_rewords(project):
    """With an LLM: free-text claims get meaning checks, the reviewer runs, corrections are
    reworded; every call is cached in the project database, so records re-render alike."""
    llm = MockLLM(default={"findings": []}, key_tag="proposal")
    with open_project(project, llm=llm) as tc:
        tc.policy = tc.policy.model_copy(
            update={"llm": tc.policy.llm.model_copy(update={"reword": True})}
        )
        free_text = [
            {
                "statement": "SQLite suits a single VM.",
                "cites": [{"kind": "file", "path": "README.md"}],
            }
        ]
        res = tc.submit(decision(alternatives=[], claims=free_text))
        purposes = [r.purpose for r in llm.requests]
        assert {"claim_entailment", "decision_review", "correction_rewording"} <= set(purposes)
        assert res.state.trace.component_versions.reviewer.startswith("llm_review@")
        before = len(llm.requests)
        tc.render(tc.state(res.state.audit_id))  # rewording again comes from the cache
        assert len(llm.requests) == before
        assert tc.verify()


def test_verdict_lines():
    class S:
        def __init__(self, code):
            self.trace = type("T", (), {"verdict": type("V", (), {"code": code})()})()
            self.status = Status.PENDING

    from core.contracts import VerdictCode

    for code in VerdictCode:
        assert verdict_line(S(code)).startswith(code.value.upper())
