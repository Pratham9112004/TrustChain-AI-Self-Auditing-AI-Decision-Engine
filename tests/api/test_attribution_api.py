"""REST API with attribution: POST /attribution/run and the read endpoints."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from core.attribution import AttributionRegistry
from core.attribution.report import AttributionReport
from core.contracts import ErrorAttribution, ReferenceMode
from core.storage import Database
from demos.phase7_learning import PLUGINS
from tests.api.test_learning_api import SETTINGS, audit, outcome
from tests.feedback.builders import make_env

N = 40


@pytest.fixture(scope="module")
def judged():
    """N audited loans of the Phase 7 world, all with outcomes (learning moved the priors)."""
    with Database() as db:
        env = make_env(db, SETTINGS)
        app = create_app(
            env.pipeline,
            repository=env.repo,
            learning=env.loop,
            attribution=AttributionRegistry.from_dir(PLUGINS / "attribution"),
        )
        with TestClient(app) as client:
            ids = []
            for i in range(N):
                result = audit(client, env, i)
                assert outcome(client, result.trace_id, i).status_code == 200
                ids.append(result.trace_id)
            yield client, env, ids


def test_run_attributes_judged_audits_in_production_mode(judged):
    client, env, ids = judged
    r = client.post("/attribution/run", json={"save": True})
    assert r.status_code == 200, r.text
    body = r.json()
    got = [ErrorAttribution.model_validate(a) for a in body["attributions"]]
    assert got and all(a.reference_mode is ReferenceMode.PRODUCTION for a in got)
    assert len(got) + body["correct"] + body["mandated"] + len(body["skipped"]) == N
    assert body["skipped"] == []  # every pipeline was rebuilt faithfully
    assert body["stored"] == len(got) and body["history"] == N
    # learning moved the priors, so later audits were made with a stored snapshot
    versions = {env.repo.load_trace(t).component_versions.source_priors for t in ids}
    assert len(versions) > 1
    again = client.post("/attribution/run", json={"trace_ids": [got[0].trace_id]}).json()
    assert again["stored"] == 0 and again["attributions"][0]["id"] == got[0].id


def test_read_one_audit_and_the_report(judged):
    client, _, _ = judged
    first = client.post("/attribution/run", json={"save": True}).json()["attributions"][0]
    r = client.get(f"/attribution/{first['trace_id']}")
    assert r.status_code == 200 and r.json()[0]["id"] == first["id"]
    assert client.get("/attribution/trc_0000000000000000").status_code == 404
    report = AttributionReport.model_validate_json(client.get("/attribution/report").content)
    assert report.mode is ReferenceMode.PRODUCTION and report.attributions > 0
    assert sum(c.share for c in report.by_cause) == pytest.approx(1.0, abs=1e-5)
    assert client.get("/log/verify").json()["ok"]


def test_unknown_or_unjudged_audits_are_skipped_not_errors(judged):
    client, _, _ = judged
    r = client.post("/attribution/run", json={"trace_ids": ["trc_0000000000000000"], "save": False})
    assert r.status_code == 200
    assert r.json()["skipped"] == [
        {"trace_id": "trc_0000000000000000", "reason": "the audit has no outcome yet"}
    ]
    assert client.post("/attribution/run", json={"bogus": 1}).status_code == 422


def test_attribution_needs_the_learning_loop():
    with Database() as db:
        env = make_env(db, SETTINGS)
        with pytest.raises(ValueError, match="needs the learning loop"):
            create_app(env.pipeline, repository=env.repo, attribution=AttributionRegistry())
        app = create_app(env.pipeline, repository=env.repo, learning=env.loop)
        with TestClient(app) as client:
            assert client.post("/attribution/run", json={}).status_code == 404
            paths = json.loads(client.get("/openapi.json").content)["paths"]
            assert not any(p.startswith("/attribution") for p in paths)
