"""Export JSON Schemas for the persisted and exchanged contracts into docs/schemas/ (ADR-011).

Run:  uv run python -m core.contracts.export_schema
A test fails if the committed files drift from the models.

JSON Schema captures structure (types, enums, ID prefixes, ranges). Cross-reference and
safety invariants are enforced only by the Pydantic models; see ARCHITECTURE.md §8.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from core.contracts.attribution import ErrorAttribution
from core.contracts.audited import AuditedDecision
from core.contracts.feedback import Outcome
from core.contracts.learning import FeedbackResult, LedgerEntry, OutcomeReport
from core.contracts.proposal import DecisionProposal
from core.contracts.trace import AuditTrace

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "docs" / "schemas"

EXPORTS: dict[str, type[BaseModel]] = {
    "audit_trace.schema.json": AuditTrace,
    "audited_decision.schema.json": AuditedDecision,
    "decision_proposal.schema.json": DecisionProposal,
    "outcome.schema.json": Outcome,
    "error_attribution.schema.json": ErrorAttribution,
    "outcome_report.schema.json": OutcomeReport,
    "feedback_result.schema.json": FeedbackResult,
    "ledger_entry.schema.json": LedgerEntry,
}


def render(model: type[BaseModel]) -> str:
    schema = model.model_json_schema(mode="validation")
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://trustchain.local/schemas/{model.__name__}.json",
        **schema,
    }
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    SCHEMA_DIR.mkdir(parents=True, exist_ok=True)
    for filename, model in EXPORTS.items():
        path = SCHEMA_DIR / filename
        path.write_text(render(model), encoding="utf-8", newline="\n")
        print(f"wrote docs/schemas/{filename}")


if __name__ == "__main__":
    main()
