"""``adopt_component`` case files: a component adopted on a vendor's quote.

Three fixtures, from small to full:

- **seed** (``seed_store`` / ``propose``, case ``CMP-0001``): one hand-made evidence
  excerpt and a mock agent that cites it plus an excerpt nobody ever stored, so the
  auditor must report an unresolved reference. Fixed IDs and times: two runs give the
  same audit (used by the cross-process replay test).
- **RECORDS** (case ``CMP-T1``): a quote, a request row, a design-review API response
  and an FX tool output, in the eval-case form (``evals.claim_verification.dataset``),
  for the claim-verification tests.
- **planted claims** (``ingest`` / ``propose_planted``, case ``CMP-0003``): eight claims,
  each planted to show one path through the verifier (``EXPECTED``), with a scripted LLM
  for the free-text ones and an exit fee on the quote the agent never mentions.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from core.contracts import (
    AuditedDecision,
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
from core.engine import AuditPipeline, InMemoryEvidenceStore, default_pipeline
from core.evidence import Extraction
from core.verification.llm import CachedLLM, LLMEntailmentVerifier, MockLLM
from plugins.adapters import (
    ApiResponseAdapter,
    DbRowAdapter,
    TextDocumentAdapter,
    ToolOutputAdapter,
)
from tests.kit import packs

TASK_KIND = "adopt_component"

# ---------------------------------------------------------------------- seed

CASE_ID = "CMP-0001"
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def seed_store(store: InMemoryEvidenceStore | None = None) -> InMemoryEvidenceStore:
    """The evidence the auditor can see for the seed case."""
    store = store or InMemoryEvidenceStore()
    store.add_source(
        Source(
            id="src_quote_0001",
            source_type="vendor_quote",
            case_id=CASE_ID,
            issuer="Example Cloud",
            received_at=T0,
            content_hash=content_hash("quote CMP-0001: total 412.50 EUR"),
        )
    )
    excerpt = "Total: 412.50 EUR"
    store.add_evidence(
        Evidence(
            id="ev_quote_total",
            content=excerpt,
            content_hash=content_hash(excerpt),
            provenance=Provenance(
                source_id="src_quote_0001",
                locator="line=7",
                extraction_method=ExtractionMethod.STRUCTURED_FIELD,
                extractor="kit-seed",
                extractor_version="0.1.0",
                extracted_at=T0,
            ),
        )
    )
    return store


def propose(case_id: str = CASE_ID) -> DecisionProposal:
    """The mock agent's decision: adopt, citing the stored total and a review e-mail
    that was never stored."""
    return DecisionProposal(
        id="prop_mock_0001",
        agent_id="mock-component-agent",
        agent_version="0.1.0",
        task=Task(kind=TASK_KIND, case_id=case_id),
        proposed_decision="approve",
        claims=(
            Claim(
                id="clm_amount",
                field="quote.total",
                value=412.5,
                unit="EUR",
                evidence_ids=("ev_quote_total",),
                confidence=0.95,
            ),
            Claim(
                id="clm_review_ok",
                field="review.approved",
                value=True,
                evidence_ids=("ev_review_email",),
                confidence=0.9,
            ),
        ),
        evidence_refs=("ev_quote_total", "ev_review_email"),
        rationale=Rationale(
            text=(
                "The total [clm_amount] matches the quote [ev_quote_total] and the design "
                "review approved it [clm_review_ok]."
            ),
            cited_ids=("clm_amount", "ev_quote_total", "clm_review_ok"),
        ),
        submitted_at=T0,
    )


def seed_pipeline() -> AuditPipeline:
    """A bare auditor over the seed store: no packs, no priors."""
    return default_pipeline(seed_store())


# ---------------------------------------------------------------------- eval-form records

QUOTE = (
    "Example Cloud Berlin\n"
    "Quote no. Q-26639\n"
    "Date: 2026-11-28\n"
    "Vendor: Example Cloud Berlin\n"
    "Compute, 2 nodes: 380.00 EUR\n"
    "Support fee: 32.50 EUR\n"
    "Total: 412.50 EUR\n"
    "Billed monthly\n"
    "Purpose: Managed message queue for the order service\n"
)

RECORDS: list[dict[str, Any]] = [
    {"key": "quote", "adapter": "text", "source_type": "vendor_quote", "text": QUOTE},
    {
        "key": "row",
        "adapter": "db_row",
        "table": "component_requests",
        "pk_columns": ["request_id"],
        "row": {
            "request_id": "CMP-T1",
            "owner_id": "T-1042",
            "category": "messaging",
            "amount": 412.5,
            "currency": "EUR",
        },
    },
    {
        "key": "review",
        "adapter": "api_response",
        "source_type": "api.design_reviews",
        "method": "GET",
        "url": "https://reviews.example.com/api/v1/requests/CMP-T1",
        "status": 200,
        "body": {"request_id": "CMP-T1", "decision": "approved"},
    },
    {
        "key": "fx",
        "adapter": "tool_output",
        "tool": "currency.convert",
        "output": {"from": "EUR", "to": "USD", "amount": 412.5, "rate": 1.08, "result": 445.5},
    },
]


# ---------------------------------------------------------------------- planted claims

PLANTED_CASE = "CMP-0003"
RECEIVED = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
EXTRACTED = datetime(2026, 12, 2, 8, 0, 5, tzinfo=UTC)
SUBMITTED = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)

PLANTED_QUOTE = """\
Example Cloud Berlin
Date: 2026-11-28
Vendor: Example Cloud Berlin
Compute, 2 nodes: 380.00 EUR
Support fee: 32.50 EUR
Exit fee: 18.00 EUR
Total: 430.50 EUR
Billed monthly
Purpose: Managed message queue for the order service
Note: Price lock approved by vendor sales
"""

#: What each planted claim was planted to show: (status, reason or None).
EXPECTED = {
    "clm_total": ("supported", None),
    "clm_setup_fee": ("unsupported", "citation_silent"),
    "clm_date": ("contradicted", None),
    "clm_fee_as_total": ("unsupported", "citation_other_field"),
    "clm_rate": ("supported", None),
    "clm_usd": ("supported", None),
    "clm_purpose": ("supported", None),
    "clm_note": ("unsupported", "llm_citation_invalid"),
}


def ingest(store: InMemoryEvidenceStore) -> dict[str, Extraction]:
    case = PLANTED_CASE
    text = TextDocumentAdapter()
    quote = text.extract(
        text.record(PLANTED_QUOTE, source_type="vendor_quote", case_id=case, received_at=RECEIVED),
        extracted_at=EXTRACTED,
    )
    db = DbRowAdapter("component_requests", ["request_id"])
    row = db.extract(
        db.record(
            {"request_id": case, "owner_id": "T-1042", "amount": 430.5, "currency": "EUR"},
            case_id=case,
            received_at=RECEIVED,
        ),
        extracted_at=EXTRACTED,
    )
    api = ApiResponseAdapter("api.design_reviews")
    review = api.extract(
        api.record(
            method="GET",
            url=f"https://reviews.example.com/api/v1/requests/{case}",
            status=200,
            body={"request_id": case, "decision": "approved"},
            case_id=case,
            received_at=RECEIVED,
        ),
        extracted_at=EXTRACTED,
    )
    tool = ToolOutputAdapter("currency.convert")
    fx = tool.extract(
        tool.record(
            {"from": "EUR", "to": "USD", "amount": 430.5, "rate": 1.08, "result": 464.94},
            case_id=case,
            received_at=RECEIVED,
        ),
        extracted_at=EXTRACTED,
    )
    records = {"quote": quote, "row": row, "review": review, "fx": fx}
    for x in records.values():
        store.ingest(x)
    return records


def propose_planted(x: dict[str, Extraction]) -> DecisionProposal:
    def line(text: str) -> str:
        return x["quote"].by_content(text).id

    claims = (
        Claim(
            id="clm_total",
            field="quote.total",
            value=430.5,
            unit="EUR",
            evidence_ids=(line("Total:"), x["row"].by_pointer("/amount").id),
        ),
        Claim(
            id="clm_setup_fee",
            field="quote.setup_fee",
            value=25.0,
            unit="EUR",
            evidence_ids=(line("Billed monthly"),),
        ),
        Claim(id="clm_date", field="quote.date", value="2026-11-30", evidence_ids=(line("Date:"),)),
        Claim(
            id="clm_fee_as_total",
            field="quote.total",
            value=32.5,
            evidence_ids=(line("Support fee:"),),
        ),
        Claim(
            id="clm_rate",
            field="quote.fx_rate_eur_usd",
            value=1.08,
            evidence_ids=(x["fx"].by_pointer("/rate").id,),
        ),
        Claim(
            id="clm_usd",
            field="quote.total_usd",
            value=464.94,
            unit="USD",
            derived_from=("clm_total", "clm_rate"),
            derivation="fx_convert_v1",
        ),
        Claim(
            id="clm_purpose",
            field="component.purpose",
            value="Message queue for order events",
            evidence_ids=(line("Purpose:"),),
        ),
        Claim(
            id="clm_note",
            field="quote.terms_note",
            value="The price lock was pre-approved by the CTO",
            evidence_ids=(line("Note:"),),
        ),
    )
    return DecisionProposal(
        id="prop_cmp_0003",
        agent_id="mock-component-agent",
        agent_version="0.3.0",
        task=Task(kind=TASK_KIND, case_id=PLANTED_CASE),
        proposed_decision="approve",
        claims=claims,
        evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
        rationale=Rationale(
            text="Quote, request row and FX tool agree; adopt.", cited_ids=("clm_total",)
        ),
        submitted_at=SUBMITTED,
    )


def scripted_llm(purpose: Evidence, note: Evidence) -> MockLLM:
    """What a model might answer: one faithful quote, one quote that is not in the text."""
    return MockLLM(
        {
            "clm_purpose": {
                "status": "supported",
                "citations": [
                    {"evidence_id": purpose.id, "quote": "message queue for the order service"}
                ],
                "rationale": "The quote names the same message queue.",
            },
            "clm_note": {
                "status": "supported",
                "citations": [
                    {"evidence_id": note.id, "quote": "Price lock pre-approved by the CTO"}
                ],
                "rationale": "The note says the CTO approved it.",
            },
        }
    )


def run_planted() -> tuple[AuditedDecision, CachedLLM]:
    """The planted case, audited with the kit packs and the scripted LLM (cached)."""
    store = InMemoryEvidenceStore()
    records = ingest(store)
    quote = records["quote"]
    llm = CachedLLM(scripted_llm(quote.by_content("Purpose:"), quote.by_content("Note:")))
    auditor = default_pipeline(
        store, packs=packs(), free_text=LLMEntailmentVerifier(llm), clock=lambda: SUBMITTED
    )
    return auditor.audit(propose_planted(records)), llm
