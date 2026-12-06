"""Shared plumbing for outcome adapters: payload parsing and Outcome construction."""

from __future__ import annotations

from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from core.contracts import AuditTrace, Outcome, OutcomeReport
from core.feedback import OutcomeAdapterError, outcome_id

P = TypeVar("P", bound=BaseModel)


def parse_payload(model: type[P], payload: dict[str, Any], adapter: str) -> P:
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise OutcomeAdapterError(
            f"{adapter}: bad payload: {exc.error_count()} error(s): {exc.errors()[0]['msg']}"
        ) from None


def build_outcome(
    adapter: str,
    report: OutcomeReport,
    trace: AuditTrace,
    *,
    target: str,
    actual: Any,
    revealed: dict[str, Any],
) -> Outcome:
    try:
        return Outcome(
            id=outcome_id(trace.trace_id, adapter),
            trace_id=trace.trace_id,
            case_id=trace.case_id,
            observed_at=report.observed_at,
            target=target,
            actual=actual,
            revealed_facts=revealed,
            reported_by=report.reported_by,
        )
    except ValidationError as exc:
        raise OutcomeAdapterError(f"{adapter}: {exc.errors()[0]['msg']}") from None
