"""The agent-side SDK: @audited over both transports, and HttpAuditor error handling."""

from __future__ import annotations

import httpx2
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from core.contracts import AuditedDecision, Decision, DecisionProposal, VerdictCode
from sdk import (
    AuditMismatchError,
    AuditRequestError,
    HttpAuditor,
    InProcessAuditor,
    audited,
)
from tests.engine.builders import claim, pipeline, proposal


def agent(case_id: str = "C-1") -> DecisionProposal:
    """A tiny agent function."""
    return proposal([claim("clm_a", "ev_1")], case_id=case_id)


@pytest.fixture
def in_process():
    return InProcessAuditor(pipeline().audit)


@pytest.fixture
def client():
    with TestClient(create_app(pipeline())) as c:
        yield c


# ---------------------------------------------------------------------- @audited


def test_decorator_returns_an_audited_decision_in_process(in_process):
    result = audited(in_process)(agent)()
    assert isinstance(result, AuditedDecision)
    assert result.trace.proposal == agent()
    # one supported claim, nothing against it, confidence 0.71 >= 0.5: approved
    assert result.verdict is VerdictCode.ALLOW
    assert not result.requires_human


def test_decorator_passes_arguments_and_keeps_metadata(in_process):
    wrapped = audited(in_process)(agent)
    assert wrapped.__name__ == "agent"
    assert wrapped.__doc__ == "A tiny agent function."
    assert wrapped(case_id="C-2").trace.case_id == "C-2"


def test_decorator_works_the_same_over_rest(in_process, client):
    local = audited(in_process)(agent)()
    remote = audited(HttpAuditor(client=client))(agent)()
    assert remote.trace.replay_view() == local.trace.replay_view()


def test_agent_must_return_a_proposal(in_process):
    with pytest.raises(TypeError, match="must return a DecisionProposal, got dict"):
        audited(in_process)(lambda: {"proposed_decision": "approve"})()


def test_async_agents_are_rejected_up_front(in_process):
    async def async_agent() -> DecisionProposal:  # pragma: no cover - never called
        return agent()

    with pytest.raises(TypeError, match="synchronous"):
        audited(in_process)(async_agent)


def test_auditor_must_return_an_audited_decision():
    with pytest.raises(TypeError, match="not AuditedDecision"):
        audited(InProcessAuditor(lambda p: "ok"))(agent)()


def test_an_audit_of_a_different_proposal_is_rejected():
    other = pipeline().audit(proposal(pid="prop_other"))
    with pytest.raises(AuditMismatchError, match="different proposal"):
        audited(InProcessAuditor(lambda p: other))(agent)()


# ---------------------------------------------------------------------- HttpAuditor


@pytest.mark.parametrize("kwargs", [{}, {"base_url": "http://x", "client": object()}])
def test_http_auditor_needs_exactly_one_target(kwargs):
    with pytest.raises(ValueError, match="exactly one"):
        HttpAuditor(**kwargs)


def _mock(status: int, **response_kw) -> httpx2.Client:
    transport = httpx2.MockTransport(lambda request: httpx2.Response(status, **response_kw))
    return httpx2.Client(transport=transport, base_url="http://auditor")


@pytest.mark.parametrize(
    ("status", "response_kw", "detail"),
    [
        (422, {"json": {"detail": [{"msg": "bad"}]}}, [{"msg": "bad"}]),
        (500, {"json": {"error": "boom"}}, {"error": "boom"}),
        (502, {"json": ["not", "an", "object"]}, ["not", "an", "object"]),
        (503, {"text": "upstream down"}, "upstream down"),
    ],
)
def test_http_errors_become_audit_request_errors(status, response_kw, detail):
    with pytest.raises(AuditRequestError) as err:
        HttpAuditor(client=_mock(status, **response_kw)).audit(agent())
    assert err.value.status_code == status
    assert err.value.detail == detail


def test_http_auditor_rejects_a_tampered_trace(client):
    shady = proposal([claim("clm_a", "ev_nope")])
    good = HttpAuditor(client=client).audit(shady).model_dump(mode="json")
    verdict = good["trace"]["verdict"]
    # hide the unresolved reference, keep the (self-consistent) low-confidence blocker
    verdict["blockers"] = [b for b in verdict["blockers"] if b["code"] == "low_confidence"]
    with pytest.raises(ValueError, match=r"misses blocker.*unresolved_reference"):
        HttpAuditor(client=_mock(200, json=good)).audit(shady)


def test_http_auditor_closes_only_its_own_client():
    owned = HttpAuditor("http://localhost:9")
    with owned:
        pass
    assert owned._client.is_closed

    given = _mock(200)
    with HttpAuditor(client=given):
        pass
    assert not given.is_closed


# ---------------------------------------------------------------------- self-consistency


class Sampler:
    """An agent that proposes approve first, then the given decisions on re-runs."""

    def __init__(self, *reruns: str) -> None:
        self.decisions = ["approve", *reruns]
        self.calls: list[tuple] = []

    def __call__(self, case_id: str = "C-1") -> DecisionProposal:
        i = len(self.calls)
        self.calls.append((case_id,))
        p = proposal([claim("clm_a", "ev_1")], case_id=case_id, pid=f"prop_r{i}")
        return p.model_copy(update={"proposed_decision": Decision(self.decisions[i])})


@pytest.mark.parametrize("transport", ["in_process", "rest"])
def test_samples_re_run_the_agent_and_feed_agreement(transport, in_process, client):
    auditor = in_process if transport == "in_process" else HttpAuditor(client=client)
    agent_fn = Sampler("approve", "deny")
    result = audited(auditor, samples=2)(agent_fn)(case_id="C-1")
    assert agent_fn.calls == [("C-1",)] * 3  # the original and two re-runs, same args
    assert result.trace.proposal.id == "prop_r0"  # the first call is what gets audited
    assert [s.proposal_id for s in result.trace.self_consistency.samples] == [
        "prop_r1",
        "prop_r2",
    ]
    agreement = next(c for c in result.trace.verdict.confidence.components if c.name == "agreement")
    assert agreement.value == pytest.approx(2 / 3, abs=1e-6)


def test_without_samples_the_agent_runs_once_and_one_argument_auditors_still_work():
    agent_fn = Sampler()
    result = audited(InProcessAuditor(lambda p: pipeline().audit(p)))(agent_fn)()
    assert len(agent_fn.calls) == 1 and result.trace.self_consistency is None


def test_rerun_results_must_be_proposals_too(in_process):
    answers = iter([agent(), "not a proposal"])
    with pytest.raises(TypeError, match="must return a DecisionProposal"):
        audited(in_process, samples=1)(lambda: next(answers))()


def test_negative_samples_are_refused():
    with pytest.raises(ValueError, match="samples must be >= 0"):
        audited(InProcessAuditor(pipeline().audit), samples=-1)
