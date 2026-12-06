"""REST API with a learning loop: POST /outcome and the learning read endpoints."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from core.contracts import AuditedDecision, FeedbackResult, LedgerEntry
from core.contracts.calibration import CalibrationSettings
from core.feedback import LearningSettings
from core.storage import Database
from demos.phase7_learning import case_file
from tests.feedback.builders import WORLD, base_registry, loan_report, make_env

SCHEMAS = Path(__file__).resolve().parents[2] / "docs" / "schemas"
SETTINGS = LearningSettings(
    refit_every=2,
    calibration=CalibrationSettings(window=20, min_samples=4, min_per_class=1, isotonic_min=10),
)


@pytest.fixture
def env():
    with Database() as db:
        yield make_env(db, SETTINGS)


@pytest.fixture
def client(env):
    with TestClient(create_app(env.pipeline, repository=env.repo, learning=env.loop)) as c:
        yield c


def audit(client, env, i: int) -> AuditedDecision:
    proposal = case_file(WORLD.case(i), env.store)
    r = client.post("/audit", json=json.loads(proposal.model_dump_json()))
    assert r.status_code == 200, r.text
    return AuditedDecision.model_validate_json(r.content)


def outcome(client, trace_id: str, i: int, **payload):
    report = loan_report(trace_id, WORLD.case(i), **payload)
    return client.post("/outcome", json=json.loads(report.model_dump_json()))


def schema(name: str) -> dict:
    return json.loads((SCHEMAS / name).read_text(encoding="utf-8"))


def test_outcome_round_trip(client, env):
    result = audit(client, env, 0)
    r = outcome(client, result.trace_id, 0)
    assert r.status_code == 200, r.text
    jsonschema.validate(r.json(), schema("feedback_result.schema.json"))
    fb = FeedbackResult.model_validate_json(r.content)
    assert fb.record.trace_id == result.trace_id
    assert fb.record.raw_confidence == result.trace.verdict.confidence.overall
    assert client.get("/log/verify").json()["ok"] is True


def test_outcome_refusals(client, env):
    result = audit(client, env, 0)
    assert outcome(client, "trc_nope", 0).status_code == 404
    assert outcome(client, result.trace_id, 0, defaulted="yes").status_code == 422
    assert outcome(client, result.trace_id, 0).status_code == 200
    again = outcome(client, result.trace_id, 0)
    assert again.status_code == 409 and "already has an outcome" in again.json()["detail"]
    changed = outcome(client, result.trace_id, 0, defaulted=not WORLD.case(0).defaulted)
    assert changed.status_code == 409
    bad = loan_report(result.trace_id, WORLD.case(0)).model_dump(mode="json") | {"adapter": "x"}
    assert client.post("/outcome", json=bad).status_code == 422
    assert client.post("/outcome", json={"trace_id": "nope"}).status_code == 422


def test_audits_use_learned_reliability_and_carry_calibration(client, env):
    first = audit(client, env, 0)
    assert first.trace.component_versions.source_priors == base_registry().version
    assert first.calibrated_confidence is None
    for i in range(6):
        res = first if i == 0 else audit(client, env, i)
        assert outcome(client, res.trace_id, i).status_code == 200
    later = audit(client, env, 20)
    assert later.trace.component_versions.source_priors == env.loop.registry().version
    assert later.trace.component_versions.source_priors != base_registry().version
    model = env.loop.calibration()
    assert model is not None and model.active
    cc = later.calibrated_confidence
    assert cc is not None and cc.model == model.version
    assert cc.raw == later.trace.verdict.confidence.overall
    jsonschema.validate(
        json.loads(later.model_dump_json()),
        schema("audited_decision.schema.json"),
        cls=jsonschema.Draft202012Validator,
    )


def test_learning_read_endpoints(client, env):
    assert client.get("/learning/calibration").json() is None
    assert client.get("/learning/ledger").json() == []
    for i in range(2):
        res = audit(client, env, i)
        outcome(client, res.trace_id, i)
    ledger = client.get("/learning/ledger").json()
    assert ledger and all(LedgerEntry.model_validate(e) for e in ledger)
    for e in ledger:
        jsonschema.validate(e, schema("ledger_entry.schema.json"))
    cal = client.get("/learning/ledger", params={"kind": "calibration"}).json()
    assert [e["kind"] for e in cal] == ["calibration"]
    bureau = client.get("/learning/ledger", params={"subject": "api.credit_bureau"}).json()
    assert {e["subject"] for e in bureau} == {"api.credit_bureau"} and len(bureau) == 2
    assert client.get("/learning/ledger", params={"kind": "nope"}).status_code == 422
    rel = client.get("/learning/reliability").json()
    assert rel["registry"] == env.loop.registry().version
    assert rel["source_types"]["api.credit_bureau"]["note"].startswith("learned:")
    assert client.get("/learning/calibration").json()["method"] == "none"  # 2 outcomes


def test_learning_needs_the_repository(env):
    with pytest.raises(ValueError, match="needs the repository"):
        create_app(env.pipeline, learning=env.loop)


def test_without_learning_there_is_no_outcome_endpoint():
    with Database() as db, TestClient(create_app(make_env(db).pipeline)) as c:
        assert c.post("/outcome", json={}).status_code == 404
