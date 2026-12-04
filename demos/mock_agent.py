"""A throwaway mock agent that drives the Phase 1 skeleton. Not a real agent.

It always proposes APPROVE for a made-up expense claim, with two claims:

- ``clm_amount`` cites ``ev_receipt_total``, which is in the store and resolves;
- ``clm_manager_ok`` cites ``ev_manager_email``, which the store has never seen, so the
  auditor must report it as an unresolved reference.

Everything is fixed (IDs, timestamps), so two runs produce the same proposal and,
with the same store, the same audit.
"""

from __future__ import annotations

from datetime import UTC, datetime

from core.contracts import (
    Claim,
    DecisionProposal,
    Evidence,
    ExtractionMethod,
    Provenance,
    Rationale,
    Source,
    Task,
    content_hash,
)
from core.engine import InMemoryEvidenceStore

CASE_ID = "EXP-0001"
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def seed_store(store: InMemoryEvidenceStore | None = None) -> InMemoryEvidenceStore:
    """The evidence the auditor can see for the demo case."""
    store = store or InMemoryEvidenceStore()
    store.add_source(
        Source(
            id="src_receipt_0001",
            source_type="receipt",
            case_id=CASE_ID,
            issuer="Example Hotel",
            received_at=T0,
            content_hash=content_hash("receipt EXP-0001: total 412.50 EUR"),
        )
    )
    excerpt = "Total: 412.50 EUR"
    store.add_evidence(
        Evidence(
            id="ev_receipt_total",
            content=excerpt,
            content_hash=content_hash(excerpt),
            provenance=Provenance(
                source_id="src_receipt_0001",
                locator="line=7",
                extraction_method=ExtractionMethod.STRUCTURED_FIELD,
                extractor="demo-seed",
                extractor_version="0.1.0",
                extracted_at=T0,
            ),
        )
    )
    return store


def propose(case_id: str = CASE_ID) -> DecisionProposal:
    """The mock agent's decision for ``case_id``. Plain function; no auditor inside."""
    return DecisionProposal(
        id="prop_mock_0001",
        agent_id="mock-expense-agent",
        agent_version="0.1.0",
        task=Task(kind="expense_reimbursement", case_id=case_id),
        proposed_decision="approve",
        claims=(
            Claim(
                id="clm_amount",
                field="expense.amount",
                value=412.5,
                unit="EUR",
                evidence_ids=("ev_receipt_total",),
                confidence=0.95,
            ),
            Claim(
                id="clm_manager_ok",
                field="expense.manager_approved",
                value=True,
                evidence_ids=("ev_manager_email",),
                confidence=0.9,
            ),
        ),
        evidence_refs=("ev_receipt_total", "ev_manager_email"),
        rationale=Rationale(
            text=(
                "Amount [clm_amount] matches the receipt [ev_receipt_total] and the manager "
                "approved it [clm_manager_ok]."
            ),
            cited_ids=("clm_amount", "ev_receipt_total", "clm_manager_ok"),
        ),
        submitted_at=T0,
    )
