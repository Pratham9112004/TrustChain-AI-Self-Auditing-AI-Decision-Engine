"""The agent-side SDK: @audited over both transports, and HttpAuditor error handling."""

from __future__ import annotations

import httpx2
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from core.contracts import AuditedDecision, Decision, DecisionProposal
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
    assert result.decision is Decision.ESCALATE_TO_HUMAN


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
