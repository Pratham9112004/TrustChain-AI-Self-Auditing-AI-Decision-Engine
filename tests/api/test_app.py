"""REST API: POST /audit, GET /health, error handling."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import jsonschema
import pytest
from fastapi.testclient import TestClient

from api.app import app as default_app
from api.app import create_app
from core.contracts import AuditedDecision, Decision
from core.engine import AuditPipeline, StageOutput
from core.engine.stages import ClaimVerifier, default_stages
from tests.engine.builders import claim, fixed_clock, pipeline, proposal, standard_store

SCHEMAS = Path(__file__).resolve().parents[2] / "docs" / "schemas"


def body(p) -> dict:
    return json.loads(p.model_dump_json())


@pytest.fixture
def client():
    with TestClient(create_app(pipeline())) as c:
        yield c


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["auditor"].startswith("0.1.0+")


def test_audit_returns_an_audited_decision_for_an_escalation(client):
    p = proposal([claim("clm_a", "ev_1"), claim("clm_b", "ev_nope", field="x.owner")])
    r = client.post("/audit", json=body(p))
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"
    result = AuditedDecision.model_validate_json(r.content)
    assert result.verdict.value == "escalate_to_human"
    assert result.trace.unresolved_refs == ("ev_nope",)
    schema = json.loads((SCHEMAS / "audited_decision.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(r.json(), schema, cls=jsonschema.Draft202012Validator)


def test_audit_returns_the_same_trace_as_the_engine(client):
    p = proposal([claim("clm_a", "ev_1")])
    over_http = AuditedDecision.model_validate_json(client.post("/audit", json=body(p)).content)
    direct = pipeline().audit(p)
    assert over_http.trace.replay_view() == direct.trace.replay_view()


@pytest.mark.parametrize(
    "payload",
    [
        {"id": "prop_1"},  # missing fields
        "not even an object",
    ],
)
def test_malformed_requests_get_422(client, payload):
    assert client.post("/audit", json=payload).status_code == 422


def test_ill_formed_proposals_get_422_with_the_reason(client):
    p = body(proposal([claim("clm_a", "ev_1")]))
    p["claims"].append(p["claims"][0])  # duplicate claim id
    r = client.post("/audit", json=p)
    assert r.status_code == 422
    assert "duplicate ids" in json.dumps(r.json())


def test_an_internal_audit_failure_is_a_500_without_internals(caplog):
    class ForgetfulVerifier(ClaimVerifier):
        def run(self, ctx):
            return StageOutput(summary="forgot", updates={"verifications": ()})

    stages = default_stages()
    stages[2] = ForgetfulVerifier()
    broken = AuditPipeline(stages, standard_store(), clock=fixed_clock)
    with caplog.at_level(logging.ERROR, logger="api.app"), TestClient(create_app(broken)) as c:
        r = c.post("/audit", json=body(proposal([claim("clm_a", "ev_1")])))
    assert r.status_code == 500
    assert r.json() == {"detail": "audit failed"}
    assert "audit of prop_1 failed" in caplog.text


def test_module_level_app_runs_with_an_empty_store():
    with TestClient(default_app) as c:
        r = c.post("/audit", json=body(proposal([claim("clm_a", "ev_1")])))
    assert r.status_code == 200
    assert r.json()["trace"]["unresolved_refs"] == ["ev_1"]


def test_openapi_documents_the_audit_endpoint(client):
    spec = client.get("/openapi.json").json()
    assert "/audit" in spec["paths"]
    assert "AuditedDecision" in json.dumps(spec["paths"]["/audit"])


# ---------------------------------------------------------------------- request edge cases


def test_unknown_fields_are_rejected(client):
    payload = body(proposal())
    payload["priority"] = "high"  # contracts are closed (extra="forbid")
    assert client.post("/audit", json=payload).status_code == 422


def test_naive_timestamps_are_rejected(client):
    payload = body(proposal())
    payload["submitted_at"] = "2026-12-01T09:00:00"  # no timezone
    assert client.post("/audit", json=payload).status_code == 422


def test_invalid_json_is_rejected(client):
    r = client.post("/audit", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 422


def test_wrong_id_prefix_is_rejected(client):
    payload = body(proposal([claim("clm_a", "ev_1")]))
    payload["claims"][0]["id"] = "obs_a"  # agents may not mint auditor observations
    assert client.post("/audit", json=payload).status_code == 422


def test_audit_only_accepts_post(client):
    assert client.get("/audit").status_code == 405


def test_unknown_routes_are_404(client):
    assert client.get("/nope").status_code == 404


# ---------------------------------------------------------------------- concurrency


def test_concurrent_requests_get_their_own_audits():
    """Many agents at once against a real server: no cross-talk, every trace valid."""
    from concurrent.futures import ThreadPoolExecutor

    from demos.phase1_skeleton import serve_in_thread
    from sdk import HttpAuditor

    proposals = [
        proposal([claim("clm_a", "ev_1" if i % 2 else "ev_nope")], pid=f"prop_{i}")
        for i in range(24)
    ]
    with serve_in_thread(create_app(pipeline())) as url:

        def send(p):
            with HttpAuditor(url) as auditor:
                return p, auditor.audit(p)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(send, proposals))

    for p, result in results:
        assert result.trace.proposal_hash == p.content_hash()
        assert result.trace.replay_view() == pipeline().audit(p).trace.replay_view()


# ---------------------------------------------------------------------- POST /audit/sampled


def rerun(p, decision, i=0):
    return p.model_copy(update={"id": f"prop_s{i}", "proposed_decision": Decision(decision)})


def test_sampled_audit_matches_the_engine(client):
    p = proposal([claim("clm_a", "ev_1")])
    samples = [rerun(p, "approve", 0), rerun(p, "deny", 1)]
    request = {"proposal": body(p), "samples": [body(s) for s in samples]}
    r = client.post("/audit/sampled", json=request)
    assert r.status_code == 200
    result = AuditedDecision.model_validate_json(r.content)
    assert result.trace.replay_view() == pipeline().audit(p, samples).trace.replay_view()
    names = [c.name for c in result.trace.verdict.confidence.components]
    assert "agreement" in names


def test_a_sample_of_another_agent_gets_422(client):
    p = proposal([claim("clm_a", "ev_1")])
    other = p.model_copy(update={"id": "prop_s", "agent_id": "someone-else"})
    r = client.post("/audit/sampled", json={"proposal": body(p), "samples": [body(other)]})
    assert r.status_code == 422
    assert "someone-else" in json.dumps(r.json())


def test_a_sampled_request_needs_samples(client):
    p = proposal([claim("clm_a", "ev_1")])
    r = client.post("/audit/sampled", json={"proposal": body(p), "samples": []})
    assert r.status_code == 422


def test_openapi_documents_the_sampled_endpoint(client):
    spec = client.get("/openapi.json").json()
    assert "AuditRequest" in json.dumps(spec["paths"]["/audit/sampled"])


# ---------------------------------------------------------------- with storage (ADR-035)


@pytest.fixture
def stored_client():
    from core.graph import GraphRepository
    from core.storage import Database

    with Database() as db:
        repo = GraphRepository(db)
        with TestClient(create_app(pipeline(), repository=repo)) as c:
            yield c, repo


def test_every_audit_is_stored_and_logged_before_the_response(stored_client):
    c, repo = stored_client
    r = c.post("/audit", json=body(proposal([claim("clm_x", "ev_1")], cites=("ev_1",))))
    assert r.status_code == 200
    trace_id = r.json()["trace_id"]
    assert repo.trace_ids() == (trace_id,) and len(repo.log) == 1
    got = c.get(f"/traces/{trace_id}")
    assert got.status_code == 200 and got.json() == r.json()["trace"]
    v = c.get("/log/verify").json()
    assert v["ok"] and v["entries"] == 1 and v["head"] == repo.log.head()


def test_an_unknown_trace_is_404(stored_client):
    c, _ = stored_client
    assert c.get("/traces/trc_0000000000000000").status_code == 404


def test_a_tampered_trace_is_500_and_fails_verification(stored_client, caplog):
    from sqlalchemy import update

    from core.storage import schema as t

    c, repo = stored_client
    trace_id = c.post("/audit", json=body(proposal())).json()["trace_id"]
    with repo.database.engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER traces_no_update")
        text = repo.load_trace(trace_id).model_dump_json()
        conn.execute(update(t.traces).values(json=text.replace('"approve"', '"deny"', 1)))
    with caplog.at_level(logging.ERROR, logger="api.app"):
        assert c.get(f"/traces/{trace_id}").status_code == 500
    v = c.get("/log/verify").json()
    assert not v["ok"] and v["first_bad_seq"] == 1


def test_without_storage_there_are_no_trace_or_log_routes(client):
    assert client.get("/log/verify").status_code == 404
