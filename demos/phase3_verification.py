"""Phase 3 demo: every claim SUPPORTED / CONTRADICTED / UNSUPPORTED, with the method used.

    uv run python -m demos.phase3_verification

One expense case (EXP-0003) goes through the real adapters, and an agent proposes to
approve it with eight claims, each planted to show one path through the verifier:

- a true total, backed by the receipt and the DB row (Layer 1, field map);
- a made-up tax figure citing a line that says nothing about it (UNSUPPORTED);
- a wrong date (CONTRADICTED);
- the city-tax line cited as if it were the total (UNSUPPORTED, wrong field);
- the USD amount, recomputed by the auditor from its own observations (derivation);
- the trip purpose, judged by the LLM layer with a verbatim, validated quote;
- the merchant's booking note, where the "LLM" cites text that is not in the excerpt:
  the citation validator rejects the answer;
- and the receipt shows a minibar charge the agent never mentions (Layer 3 omission).

No API key is needed: the LLM is a scripted ``MockLLM`` behind the real entailment
verifier, cache and citation validator. Swap in ``plugins.llm.anthropic`` for a model.

Exit code 0 only if every claim gets the status it was planted to get.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from core.contracts import (
    AuditedDecision,
    Claim,
    DecisionProposal,
    Evidence,
    Rationale,
    Task,
)
from core.engine import InMemoryEvidenceStore, default_pipeline
from core.evidence import Extraction
from core.verification.llm import CachedLLM, LLMEntailmentVerifier, MockLLM
from core.verification.pack import PackRegistry
from plugins.adapters import (
    ApiResponseAdapter,
    DbRowAdapter,
    TextDocumentAdapter,
    ToolOutputAdapter,
)

ROOT = Path(__file__).resolve().parents[1]
PACKS = ROOT / "plugins" / "verification_packs"
CASE = "EXP-0003"
RECEIVED = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
EXTRACTED = datetime(2026, 12, 2, 8, 0, 5, tzinfo=UTC)
SUBMITTED = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)

RECEIPT = """\
Example Hotel Berlin
Date: 2026-11-28
Merchant: Example Hotel Berlin
Room, 2 nights: 380.00 EUR
City tax: 32.50 EUR
Minibar: 18.00 EUR
Total: 430.50 EUR
Paid by card
Purpose: Quarterly team offsite, Hamburg
Note: Late check-out approved by front desk
"""

#: What each claim was planted to show: (status, reason or None).
EXPECTED = {
    "clm_total": ("supported", None),
    "clm_service_fee": ("unsupported", "citation_silent"),
    "clm_date": ("contradicted", None),
    "clm_tax_as_total": ("unsupported", "citation_other_field"),
    "clm_rate": ("supported", None),
    "clm_usd": ("supported", None),
    "clm_purpose": ("supported", None),
    "clm_note": ("unsupported", "llm_citation_invalid"),
}


def ingest(store: InMemoryEvidenceStore) -> dict[str, Extraction]:
    text = TextDocumentAdapter()
    receipt = text.extract(
        text.record(RECEIPT, source_type="receipt", case_id=CASE, received_at=RECEIVED),
        extracted_at=EXTRACTED,
    )
    db = DbRowAdapter("expense_claims", ["claim_id"])
    row = db.extract(
        db.record(
            {"claim_id": CASE, "employee_id": "E-1042", "amount": 430.5, "currency": "EUR"},
            case_id=CASE,
            received_at=RECEIVED,
        ),
        extracted_at=EXTRACTED,
    )
    api = ApiResponseAdapter("api.approvals")
    approval = api.extract(
        api.record(
            method="GET",
            url=f"https://approvals.example.com/api/v1/requests/{CASE}",
            status=200,
            body={"request_id": CASE, "decision": "approved"},
            case_id=CASE,
            received_at=RECEIVED,
        ),
        extracted_at=EXTRACTED,
    )
    tool = ToolOutputAdapter("currency.convert")
    fx = tool.extract(
        tool.record(
            {"from": "EUR", "to": "USD", "amount": 430.5, "rate": 1.08, "result": 464.94},
            case_id=CASE,
            received_at=RECEIVED,
        ),
        extracted_at=EXTRACTED,
    )
    records = {"receipt": receipt, "row": row, "approval": approval, "fx": fx}
    for x in records.values():
        store.ingest(x)
    return records


def propose(x: dict[str, Extraction]) -> DecisionProposal:
    def line(text: str) -> str:
        return x["receipt"].by_content(text).id

    claims = (
        Claim(
            id="clm_total",
            field="expense.amount",
            value=430.5,
            unit="EUR",
            evidence_ids=(line("Total:"), x["row"].by_pointer("/amount").id),
        ),
        Claim(
            id="clm_service_fee",
            field="expense.service_fee",
            value=25.0,
            unit="EUR",
            evidence_ids=(line("Paid by card"),),
        ),
        Claim(
            id="clm_date", field="expense.date", value="2026-11-30", evidence_ids=(line("Date:"),)
        ),
        Claim(
            id="clm_tax_as_total",
            field="expense.amount",
            value=32.5,
            evidence_ids=(line("City tax:"),),
        ),
        Claim(
            id="clm_rate",
            field="expense.fx_rate_eur_usd",
            value=1.08,
            evidence_ids=(x["fx"].by_pointer("/rate").id,),
        ),
        Claim(
            id="clm_usd",
            field="expense.amount_usd",
            value=464.94,
            unit="USD",
            derived_from=("clm_total", "clm_rate"),
            derivation="fx_convert_v1",
        ),
        Claim(
            id="clm_purpose",
            field="expense.purpose",
            value="Team offsite in Hamburg",
            evidence_ids=(line("Purpose:"),),
        ),
        Claim(
            id="clm_note",
            field="expense.checkout_note",
            value="Late check-out was pre-approved by the manager",
            evidence_ids=(line("Note:"),),
        ),
    )
    return DecisionProposal(
        id="prop_exp_0003",
        agent_id="mock-expense-agent",
        agent_version="0.3.0",
        task=Task(kind="expense_reimbursement", case_id=CASE),
        proposed_decision="approve",
        claims=claims,
        evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
        rationale=Rationale(
            text="Receipt, DB row and FX tool agree; approve.", cited_ids=("clm_total",)
        ),
        submitted_at=SUBMITTED,
    )


def scripted_llm(purpose: Evidence, note: Evidence) -> MockLLM:
    """What a model might answer: one faithful quote, one quote that is not in the text."""
    return MockLLM(
        {
            "clm_purpose": {
                "status": "supported",
                "citations": [{"evidence_id": purpose.id, "quote": "team offsite, Hamburg"}],
                "rationale": "The receipt names the same offsite in Hamburg.",
            },
            "clm_note": {
                "status": "supported",
                "citations": [
                    {"evidence_id": note.id, "quote": "Late check-out pre-approved by manager"}
                ],
                "rationale": "The note says the manager approved it.",
            },
        }
    )


def run() -> tuple[AuditedDecision, CachedLLM]:
    store = InMemoryEvidenceStore()
    records = ingest(store)
    receipt = records["receipt"]
    llm = CachedLLM(scripted_llm(receipt.by_content("Purpose:"), receipt.by_content("Note:")))
    pipeline = default_pipeline(
        store,
        packs=PackRegistry.from_dir(PACKS),
        free_text=LLMEntailmentVerifier(llm),
        clock=lambda: SUBMITTED,
    )
    return pipeline.audit(propose(records)), llm


def render(result: AuditedDecision) -> str:
    t = result.trace
    v = t.component_versions
    lines = [
        f"== Audit of {t.proposal.id} (case {t.case_id})",
        f"   verifier {v.verifier}, pack {v.verification_pack}, LLM {v.llm}",
        "",
        "== Claims",
    ]
    for c in t.proposal.claims:
        cv = t.verification_of(c.id)
        reason = f" ({cv.reason.value})" if cv.reason else ""
        lines.append(
            f"   {c.id:<17} {c.field} = {c.value!r}\n"
            f"   {'':<17} -> {cv.status.value.upper()}{reason}  "
            f"[{cv.layer.value} / {cv.method}]"
        )
        for q in cv.citations:
            lines.append(
                f"   {'':<17}    quote {q.quote!r} from {q.evidence_id}[{q.start}:{q.end}]"
            )
        for o in cv.observation_ids:
            obs = next(x for x in t.observations if x.id == o)
            lines.append(f"   {'':<17}    observed {obs.field} = {obs.value!r} ({o})")
        lines.append(f"   {'':<17}    {cv.explanation[:150]}")
    lines += ["", "== Omissions (material facts the agent left out)"]
    lines += [f"   {o.field}: {o.description}" for o in t.omissions] or ["   none"]
    lines += [
        "",
        f"== Verdict: agent proposed {t.verdict.proposed_decision.value}, "
        f"auditor says {t.verdict.decision.value}",
        "   blockers: "
        + ", ".join(f"{b.code.value}({b.subject or '-'})" for b in t.verdict.blockers),
    ]
    return "\n".join(lines)


def mismatches(result: AuditedDecision) -> list[str]:
    out = []
    for cid, (status, reason) in EXPECTED.items():
        v = result.trace.verification_of(cid)
        got = (v.status.value, v.reason.value if v.reason else None)
        if got != (status, reason):
            out.append(f"{cid}: expected {status}/{reason}, got {got[0]}/{got[1]}")
    if [o.field for o in result.trace.omissions] != ["expense.bar_amount"]:
        out.append("expected exactly one omission: expense.bar_amount")
    return out


def main(argv: Sequence[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    result, llm = run()
    print(render(result))
    print()
    print(f"   LLM calls: {llm.misses}, each answer cached for an exact replay")
    problems = mismatches(result)
    for p in problems:
        print(f"MISMATCH {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
