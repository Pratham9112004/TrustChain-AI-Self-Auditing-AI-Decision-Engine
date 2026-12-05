"""Expense cases built through the real adapters, audited with the real verification packs.

A case is described the way the eval set describes one (raw records + claims citing them),
so the evidence has real spans, real JSON pointers and real provenance.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from core.contracts import AuditedDecision, AuditTrace, ClaimVerification
from core.engine import default_pipeline
from core.verification.freetext import FreeTextVerifier
from core.verification.pack import PackRegistry, VerificationPack
from evals.claim_verification.dataset import SUBMITTED, Case, build_case

ROOT = Path(__file__).resolve().parents[2]
PACK_DIR = ROOT / "plugins" / "verification_packs"
PACKS = PackRegistry.from_dir(PACK_DIR)
EXPENSE: VerificationPack = PACKS.for_task("expense_reimbursement")  # type: ignore[assignment]

RECEIPT = (
    "Example Hotel Berlin\n"
    "Receipt no. R-26639\n"
    "Date: 2026-11-28\n"
    "Merchant: Example Hotel Berlin\n"
    "Room, 2 nights: 380.00 EUR\n"
    "City tax: 32.50 EUR\n"
    "Total: 412.50 EUR\n"
    "Paid by card\n"
    "Purpose: Quarterly team offsite, Hamburg\n"
)

RECORDS: list[dict[str, Any]] = [
    {"key": "receipt", "adapter": "text", "source_type": "receipt", "text": RECEIPT},
    {
        "key": "row",
        "adapter": "db_row",
        "table": "expense_claims",
        "pk_columns": ["claim_id"],
        "row": {
            "claim_id": "EXP-T1",
            "employee_id": "E-1042",
            "category": "lodging",
            "amount": 412.5,
            "currency": "EUR",
        },
    },
    {
        "key": "approval",
        "adapter": "api_response",
        "source_type": "api.approvals",
        "method": "GET",
        "url": "https://approvals.example.com/api/v1/requests/EXP-T1",
        "status": 200,
        "body": {"request_id": "EXP-T1", "decision": "approved"},
    },
    {
        "key": "fx",
        "adapter": "tool_output",
        "tool": "currency.convert",
        "output": {"from": "EUR", "to": "USD", "amount": 412.5, "rate": 1.08, "result": 445.5},
    },
]


def receipt(**cite: str) -> dict[str, str]:
    return {"record": "receipt", **cite}


def total() -> dict[str, str]:
    return receipt(contains="Total:")


def pointer(record: str, p: str) -> dict[str, str]:
    return {"record": record, "pointer": p}


def clm(cid: str, field: str, value: Any, *cites: dict[str, str], **extra: Any) -> dict[str, Any]:
    """A claim in eval-case form. Gold labels are irrelevant here (the tests assert)."""
    out: dict[str, Any] = {"id": cid, "field": field, "value": value, "gold": "supported"}
    out["category"] = "test"
    if "derived_from" in extra:
        out |= extra
    else:
        out["cites"] = list(cites)
        out |= extra
    return out


def case(
    *claims: dict[str, Any],
    records: list[dict[str, Any]] | None = None,
    task_kind: str = "expense_reimbursement",
) -> Case:
    return build_case(
        {
            "case_id": "EXP-T1",
            "domain": "expense",
            "task_kind": task_kind,
            "description": "test case",
            "records": deepcopy(records if records is not None else RECORDS),
            "claims": list(claims),
            "gold_omissions": [],
        }
    )


def audit(
    c: Case, *, free_text: FreeTextVerifier | None = None, packs: PackRegistry | None = PACKS
) -> AuditedDecision:
    pipeline = default_pipeline(c.store, packs=packs, free_text=free_text, clock=lambda: SUBMITTED)
    return pipeline.audit(c.proposal)


def verify(
    *claims: dict[str, Any],
    records: list[dict[str, Any]] | None = None,
    free_text: FreeTextVerifier | None = None,
) -> dict[str, ClaimVerification]:
    """Audit one case and return its verifications by claim ID."""
    trace: AuditTrace = audit(case(*claims, records=records), free_text=free_text).trace
    return {v.claim_id: v for v in trace.verifications}


def with_receipt(text: str) -> list[dict[str, Any]]:
    records = deepcopy(RECORDS)
    records[0]["text"] = text
    return records
