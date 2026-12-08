"""Kit ``adopt_component`` cases built through the real adapters and the kit's packs.

A case is described the way the eval set describes one (raw records + claims citing them),
so the evidence has real spans, real JSON pointers and real provenance.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from core.contracts import AuditedDecision, AuditTrace, ClaimVerification
from core.engine import default_pipeline
from core.verification.freetext import FreeTextVerifier
from core.verification.pack import PackRegistry, VerificationPack
from evals.claim_verification.dataset import SUBMITTED, Case, build_case
from tests.kit import PLUGINS, packs
from tests.kit.component import QUOTE, RECORDS, TASK_KIND

PACK_DIR = PLUGINS / "verification_packs"
PACKS = packs()
COMPONENT: VerificationPack = PACKS.for_task(TASK_KIND)  # type: ignore[assignment]

__all__ = ["COMPONENT", "PACKS", "PACK_DIR", "QUOTE", "RECORDS"]


def quote(**cite: str) -> dict[str, str]:
    return {"record": "quote", **cite}


def total() -> dict[str, str]:
    return quote(contains="Total:")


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
    task_kind: str = TASK_KIND,
) -> Case:
    return build_case(
        {
            "case_id": "CMP-T1",
            "domain": "kit",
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


def with_quote(text: str) -> list[dict[str, Any]]:
    records = deepcopy(RECORDS)
    records[0]["text"] = text
    return records
