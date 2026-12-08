"""The service's side of the hooks: origins (ADR-068), gated tool calls and single-use
approval (ADR-065), and learning from a person's outcome reports (ADR-067)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.contracts import (
    ApprovalChannel,
    HumanChoice,
    OutcomeReporter,
    OutcomeStatus,
    ToolCallStage,
)
from tests.trustchain.builders import action, decision
from trustchain.commands import action_key
from trustchain.records import Status
from trustchain.service import TrustChainError, brief
from trustchain.submission import CallRef, Origin


def key_of(tc, state):
    a = state.trace.proposal.action
    return action_key(a.tool, a.command, a.paths, a.content, a.cwd or str(tc.paths.root))


def record(tc, state):
    return (tc.paths.folder(state.visibility) / f"{state.audit_id}.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- origins


@pytest.mark.parametrize("origin", [Origin.INTERCEPTED, Origin.DETECTED])
def test_a_decision_the_agent_did_not_declare_goes_to_a_person(tc, origin):
    s = tc.submit(decision(origin=origin, detected_from=("edited pyproject.toml",))).state
    assert s.status is Status.PENDING and s.origin == origin.value
    fired = [r.rule_id for r in s.trace.policy_results if r.status.value == "fail"]
    assert "rule_technical.declared_by_the_agent" in fired
    md = record(tc, s)
    assert "**Origin**" in md and "**Detected from** edited pyproject.toml" in md


def test_a_declared_decision_is_not_held_for_its_origin(tc):
    s = tc.submit(decision()).state
    assert s.status is Status.APPROVED and s.origin == "declared"
    assert "**Origin**" not in record(tc, s)


def test_an_intercepted_call_names_its_tool_call(tc):
    sub = action(
        "rm -rf build", origin=Origin.INTERCEPTED, call=CallRef(session="s1", call_id="toolu_1")
    )
    s = tc.submit(sub).state
    assert "- **Tool call** `toolu_1` in session `s1`" in record(tc, s)


# ---------------------------------------------------------------- gated tool calls


def test_call_events_are_folded_rendered_and_listed(tc):
    s = tc.submit(action("rm -rf build")).state
    assert s.status is Status.PENDING and s.calls == () and not s.ran
    tc.call_event(s.audit_id, ToolCallStage.PROMPTED, "t1", session="s1")
    s = tc.call_event(s.audit_id, ToolCallStage.FAILED, "t1", session="s1", detail="Exit code 1")
    assert [c.stage for c in s.calls] == [ToolCallStage.PROMPTED, ToolCallStage.FAILED]
    assert s.ran  # it ran, even though it failed: the approval is used
    md = record(tc, s)
    assert "tool call `t1`: the client asked the user in its permission prompt" in md
    assert "tool call `t1`: ran and failed (Exit code 1)" in md
    other = tc.submit(action("git push --force")).state
    tc.call_event(other.audit_id, ToolCallStage.HELD, "t2", render=False)
    calls = tc.gated_calls()
    assert sorted(calls) == ["t1", "t2"]
    assert [e.body.stage for e in calls["t1"]] == [ToolCallStage.PROMPTED, ToolCallStage.FAILED]
    assert tc.verify()


def test_a_persons_approval_covers_one_identical_call(tc):
    s = tc.submit(action("rm -rf build")).state
    key = key_of(tc, s)
    assert tc.action_states(key) == [tc.state(s.audit_id)]
    assert tc.approved_for(key) is None  # pending
    tc.decide(s.audit_id, HumanChoice.APPROVE, channel=ApprovalChannel.CLI, actor="me")
    assert tc.approved_for(key).audit_id == s.audit_id
    assert tc.approved_for(action_key("Bash", "rm -rf dist", (), None, str(tc.paths.root))) is None
    tc.call_event(s.audit_id, ToolCallStage.ALLOWED, "t1")
    assert tc.approved_for(key) is not None  # allowed, but not yet run
    tc.call_event(s.audit_id, ToolCallStage.RAN, "t1")
    assert tc.approved_for(key) is None  # used


def test_an_automatic_approval_never_lets_a_held_call_through(tc):
    s = tc.submit(action("ls -la")).state
    assert s.status is Status.APPROVED and s.decided_by == "auto"
    assert tc.approved_for(key_of(tc, s)) is None


def test_a_rejected_or_newer_audit_is_not_an_approval(tc):
    a = tc.submit(action("rm -rf build")).state
    tc.decide(a.audit_id, HumanChoice.REJECT, channel=ApprovalChannel.CLI, actor="me")
    b = tc.submit(action("rm -rf build", title="again")).state
    key = key_of(tc, a)
    assert tc.action_states(key)[0].audit_id == b.audit_id
    assert tc.approved_for(key) is None


def test_brief_is_short_and_points_at_the_record(tc):
    s = tc.submit(action("rm -rf build")).state
    text = brief(s, tc)
    assert text.startswith(f"TrustChain audit {s.audit_id}")
    assert f"Full audit: .trustchain/audits/shared/{s.audit_id}.md" in text
    cut = brief(s, tc, limit=60)
    assert len(cut) == 60 and cut.endswith("...")


# ---------------------------------------------------------------- learning (ADR-067)


def test_a_persons_report_is_learned_from(tc):
    s = tc.submit(decision()).state
    r = tc.report_outcome(
        s.audit_id,
        OutcomeStatus.REVERTED,
        reported_by=OutcomeReporter.USER,
        facts={"python.requires": ">=3.12"},
    )
    assert r.learned and "learned from (`fb_" in r.why and "1 source statement(s)" in r.why
    (rec,) = tc.learning.records()
    assert rec.trace_id == s.audit_id and rec.proposal_correct is False
    md = record(tc, r.state)
    assert "## Learning" in md and "going ahead was wrong" in md
    assert "Not calibrated yet" in md
    again = tc.report_outcome(s.audit_id, OutcomeStatus.HELD_UP, reported_by=OutcomeReporter.USER)
    assert not again.learned and "already learned from" in again.why
    assert len(again.state.outcomes) == 2 and len(tc.learning.records()) == 1
    assert tc.verify()


@pytest.mark.parametrize(
    ("make", "status", "reporter", "why"),
    [
        (lambda: decision(), OutcomeStatus.HELD_UP, OutcomeReporter.AGENT, "only a person's"),
        (lambda: decision(), OutcomeStatus.OTHER, OutcomeReporter.USER, "says nothing"),
        (
            lambda: action("rm -rf build"),
            OutcomeStatus.FAILED,
            OutcomeReporter.USER,
            "is pending and never went ahead",
        ),
    ],
)
def test_reports_that_are_recorded_but_not_learned_from(tc, make, status, reporter, why):
    s = tc.submit(make()).state
    r = tc.report_outcome(s.audit_id, status, reported_by=reporter)
    assert not r.learned and why in r.why
    assert r.state.outcomes[-1].status is status
    assert tc.learning.records() == ()


def test_a_fact_learning_cannot_take_records_nothing(tc):
    s = tc.submit(decision()).state
    with pytest.raises(TrustChainError, match="can't be learned from"):
        tc.report_outcome(
            s.audit_id,
            OutcomeStatus.HELD_UP,
            reported_by=OutcomeReporter.USER,
            facts={"Bad Key": 1},
        )
    assert tc.state(s.audit_id).outcomes == ()


def test_an_active_calibration_is_shown_as_advisory(tc, monkeypatch):
    s = tc.submit(decision()).state
    model = SimpleNamespace(
        active=True,
        n=40,
        method=SimpleNamespace(value="isotonic"),
        version="cal_1",
        predict=lambda raw: 0.8,
    )
    monkeypatch.setattr(type(tc.learning), "calibration", lambda self: model)
    (line,) = tc.learning_lines(s)
    assert line.startswith("Calibrated from 40 outcomes (isotonic, model `cal_1`)")
    assert "turned out right 80% of the time. Advisory" in line


def test_future_audits_use_learned_reliability(tc):
    """The collector is given the learning loop's reliability registry, so a source
    family's track record reaches the next audit's confidence."""
    s = tc.submit(decision()).state
    tc.report_outcome(
        s.audit_id,
        OutcomeStatus.HELD_UP,
        reported_by=OutcomeReporter.USER,
        facts={"python.requires": ">=3.11"},
    )
    before = s.trace.component_versions.source_priors
    learned = tc.learning.registry().version
    assert learned != tc.packs.priors.version  # one source statement checked
    nxt = tc.submit(decision(title="Use SQLite again")).state
    assert nxt.trace.component_versions.source_priors != before
