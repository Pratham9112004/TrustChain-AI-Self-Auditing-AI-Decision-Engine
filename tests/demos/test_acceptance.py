"""Phase 1 acceptance: mock agent -> audited decision with a schema-valid trace, via SDK
(in-process) and via REST, and both paths agree."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from fastapi.testclient import TestClient

from api.app import app as empty_store_app
from api.app import create_app
from core.contracts import (
    AuditedDecision,
    AuditTrace,
    UnsupportedReason,
    VerdictCode,
    VerificationStatus,
)
from demos import phase1_skeleton
from demos.mock_agent import propose, seed_store
from sdk import HttpAuditor, InProcessAuditor, audited

SCHEMAS = Path(__file__).resolve().parents[2] / "docs" / "schemas"


def _schema(name: str) -> dict:
    return json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def results() -> dict[str, AuditedDecision]:
    pipeline = phase1_skeleton.build_pipeline()
    with TestClient(create_app(pipeline)) as client:
        return {
            "sdk": audited(InProcessAuditor(pipeline.audit))(propose)(),
            "rest": audited(HttpAuditor(client=client))(propose)(),
        }


@pytest.mark.parametrize("path", ["sdk", "rest"])
def test_trace_is_valid_against_the_json_schemas_and_the_contracts(results, path):
    result = results[path]
    payload = json.loads(result.model_dump_json())
    v = jsonschema.Draft202012Validator
    jsonschema.validate(payload, _schema("audited_decision"), cls=v)
    jsonschema.validate(payload["trace"], _schema("audit_trace"), cls=v)
    assert AuditTrace.model_validate(payload["trace"]) == result.trace  # integrity re-checked


@pytest.mark.parametrize("path", ["sdk", "rest"])
def test_trace_is_mostly_empty_and_escalates(results, path):
    t = results[path].trace
    assert t.proposal == propose()
    assert results[path].verdict is VerdictCode.ESCALATE_TO_HUMAN
    assert [e.id for e in t.evidence] == ["ev_receipt_total"]
    assert [s.id for s in t.sources] == ["src_receipt_0001"]
    assert t.unresolved_refs == ("ev_manager_email",)
    assert {v.claim_id: (v.status, v.reason) for v in t.verifications} == {
        "clm_amount": (VerificationStatus.SUPPORTED, None),  # the receipt total, quoted
        "clm_manager_ok": (
            VerificationStatus.UNSUPPORTED,
            UnsupportedReason.NO_RESOLVABLE_CITATION,
        ),
    }
    assert t.observations == t.conflicts == t.policy_results == t.missing_info == ()
    # half the claims supported, on a receipt with no declared prior (0.5, counted half)
    assert t.verdict.confidence.overall == pytest.approx(0.5 * 0.5**0.5, abs=1e-6)
    assert t.verdict.confidence.below_threshold


def test_both_paths_produce_the_same_audit(results):
    assert results["sdk"].trace.replay_view() == results["rest"].trace.replay_view()


def test_seeding_twice_is_harmless():
    store = seed_store()
    assert seed_store(store) is store


# ---------------------------------------------------------------------- the demo script


def test_demo_runs_both_paths_over_a_real_socket(capsys):
    assert phase1_skeleton.main([]) == 0
    out = capsys.readouterr().out
    assert "SDK, in-process" in out and "SDK over REST" in out
    assert "Same audit on both paths (replay view): True" in out


def test_demo_against_an_external_server_and_show_trace(capsys):
    with phase1_skeleton.serve_in_thread(phase1_skeleton.demo_app()) as url:
        assert phase1_skeleton.main(["--url", url, "--show-trace"]) == 0
    out = capsys.readouterr().out
    assert '"trace_id": "trc_' in out


def test_demo_reports_failure_when_the_paths_disagree(capsys):
    # The module-level API app has an empty store, so the receipt does not resolve there.
    with phase1_skeleton.serve_in_thread(empty_store_app) as url:
        assert phase1_skeleton.main(["--url", url]) == 1
    assert "Same audit on both paths (replay view): False" in capsys.readouterr().out
