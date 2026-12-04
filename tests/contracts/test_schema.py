"""JSON Schema export (ADR-011): drift check and examples valid against the schemas."""

from __future__ import annotations

import json

import jsonschema
import pytest

from core.contracts import export_schema
from tests.contracts.builders import SCHEMAS, load_example


@pytest.mark.parametrize(("filename", "model"), list(export_schema.EXPORTS.items()))
def test_committed_schema_matches_models(filename, model):
    committed = (SCHEMAS / filename).read_text(encoding="utf-8")
    assert committed == export_schema.render(model), (
        f"docs/schemas/{filename} is stale; run: uv run python -m core.contracts.export_schema"
    )


def _schema(name: str) -> dict:
    schema = json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return schema


@pytest.mark.parametrize("name", ["audit_trace", "outcome", "error_attribution"])
def test_examples_validate_against_json_schema(name):
    jsonschema.validate(load_example(name), _schema(name), cls=jsonschema.Draft202012Validator)


def test_embedded_proposal_validates_against_proposal_schema():
    proposal = load_example("audit_trace")["proposal"]
    jsonschema.validate(proposal, _schema("decision_proposal"), cls=jsonschema.Draft202012Validator)


def test_json_schema_enforces_id_prefixes():
    trace = load_example("audit_trace")
    trace["evidence"][0]["id"] = "clm_not_evidence"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(trace, _schema("audit_trace"), cls=jsonschema.Draft202012Validator)


def test_json_schema_cannot_see_cross_references():
    """Documented limit: a dangling auditor reference passes the schema, not the model."""
    trace = load_example("audit_trace")
    trace["policy_results"][0]["claim_ids"] = ["obs_ghost"]
    jsonschema.validate(trace, _schema("audit_trace"), cls=jsonschema.Draft202012Validator)


def test_main_writes_every_schema(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(export_schema, "SCHEMA_DIR", tmp_path)
    export_schema.main()
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(export_schema.EXPORTS)
    assert "audit_trace.schema.json" in capsys.readouterr().out
