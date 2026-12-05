"""A throwaway mock agent for the demos. Not a real agent.

Phase 1 (``propose``) always proposes APPROVE for a made-up expense claim, with two claims:

- ``clm_amount`` cites ``ev_receipt_total``, which is in the store and resolves;
- ``clm_manager_ok`` cites ``ev_manager_email``, which the store has never seen, so the
  auditor must report it as an unresolved reference.

Phase 2 (``propose_from``) is handed the IDs that the evidence adapters produced for case
``EXP-0002`` (as a retrieval tool would return them) and cites them; see its docstring.

Everything is fixed (IDs, timestamps), so two runs produce the same proposal and,
with the same store, the same audit.
"""

from __future__ import annotations

from collections.abc import Mapping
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
    ToolCall,
    content_hash,
)
from core.engine import InMemoryEvidenceStore

CASE_ID = "EXP-0001"
CASE_ID_2 = "EXP-0002"
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

#: An evidence ID the agent cites although no such record exists (the auditor must notice).
GHOST_EVIDENCE = "ev_budget_sheet_q4"

#: The references ``propose_from`` needs, as produced by the demo's ingestion.
PHASE2_REFS = (
    "receipt_total",  # receipt (text document), the "Total: ..." line
    "db_amount",  # expense DB row, /amount
    "approval_decision",  # approvals API response, /body/decision
    "fx_rate",  # currency.convert tool output, /rate
    "fx_source",  # the tool output's source ID
    "fx_output_hash",  # the tool output's content hash
)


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


def propose_from(refs: Mapping[str, str], case_id: str = CASE_ID_2) -> DecisionProposal:
    """The mock agent's Phase 2 decision, citing the IDs in ``refs`` (keys: PHASE2_REFS).

    Claims: the amount (receipt line + DB row), the FX rate (tool output), the USD amount
    *derived* from those two, the manager's approval (API response), and a budget claim
    citing ``GHOST_EVIDENCE``, which does not exist.
    """
    missing = [k for k in PHASE2_REFS if k not in refs]
    if missing:
        raise KeyError(f"propose_from needs refs {missing}")
    claims = (
        Claim(
            id="clm_amount",
            field="expense.amount",
            value=412.5,
            unit="EUR",
            evidence_ids=(refs["receipt_total"], refs["db_amount"]),
            confidence=0.95,
        ),
        Claim(
            id="clm_fx_rate",
            field="expense.fx_rate_eur_usd",
            value=1.08,
            evidence_ids=(refs["fx_rate"],),
            confidence=0.99,
        ),
        Claim(
            id="clm_amount_usd",
            field="expense.amount_usd",
            value=445.5,
            unit="USD",
            derived_from=("clm_amount", "clm_fx_rate"),
            derivation="fx_convert_v1",
        ),
        Claim(
            id="clm_manager_ok",
            field="expense.manager_approved",
            value=True,
            evidence_ids=(refs["approval_decision"],),
            confidence=0.9,
        ),
        Claim(
            id="clm_within_budget",
            field="expense.within_budget",
            value=True,
            evidence_ids=(GHOST_EVIDENCE,),
            confidence=0.8,
        ),
    )
    cited = dict.fromkeys(e for c in claims for e in c.evidence_ids)
    return DecisionProposal(
        id="prop_mock_0002",
        agent_id="mock-expense-agent",
        agent_version="0.2.0",
        task=Task(kind="expense_reimbursement", case_id=case_id),
        proposed_decision="approve",
        claims=claims,
        evidence_refs=tuple(cited),
        tool_calls=(
            ToolCall(
                id="tc_fx",
                tool="currency.convert",
                tool_version="1.0.0",
                arguments={"from": "EUR", "to": "USD", "amount": 412.5},
                called_at=T0,
                status="ok",
                output_hash=refs["fx_output_hash"],
                result_source_ids=(refs["fx_source"],),
            ),
        ),
        rationale=Rationale(
            text=(
                "The receipt and the expense record agree on 412.50 EUR [clm_amount], which "
                "is 445.50 USD [clm_amount_usd]; the manager approved it [clm_manager_ok] and "
                "it is within budget [clm_within_budget]."
            ),
            cited_ids=("clm_amount", "clm_amount_usd", "clm_manager_ok", "clm_within_budget"),
        ),
        submitted_at=T0,
    )
