"""Phase 2 demo: raw records -> adapters -> evidence store -> audit -> evidence graph.

    uv run python -m demos.phase2_evidence                 # in-memory database
    uv run python -m demos.phase2_evidence --db demo.db    # keep the SQLite database
    uv run python -m demos.phase2_evidence --example       # also the fully verified example
    uv run python -m demos.phase2_evidence --full          # list structural edges too
    uv run python -m demos.phase2_evidence --json          # print the graph as node-link JSON

Four raw records for expense case EXP-0002 go through the four format adapters (a
receipt as a text document, the expense DB row, the approvals API response, a currency
tool's output) into a SQLite evidence store. The mock agent cites what it was given,
plus one evidence ID that does not exist. The audit's graph is saved, then the demo
prints it, traces every claim back to the raw bytes, and lists the evidence for and
against each claim.

This demo runs without a verification pack (see ``demos.phase3_verification`` for one),
so only the claim-guided parse checks claims: the two numeric claims get ``supports``
edges from the exact spans quoted, and the rest stay "cited, unverified". ``--example``
shows the hand-written, fully verified example trace.

Exit code 0 only if every resolvable citation re-reads from raw content, and the stored
graph index equals the graph rebuilt from the stored trace.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import networkx as nx

from core.contracts import AuditedDecision, AuditTrace
from core.engine import default_pipeline
from core.evidence import Extraction, SourceRegistry, SqlEvidenceStore
from core.graph import (
    ClaimLineage,
    GraphRepository,
    RawStatus,
    build_graph,
    claim_ids,
    evidence_for_against,
    lineage,
    render_for_against,
    render_graph,
    render_lineage,
    to_node_link_json,
)
from core.storage import Database
from demos.mock_agent import CASE_ID_2, propose_from
from plugins.adapters import (
    ApiResponseAdapter,
    DbRowAdapter,
    TextDocumentAdapter,
    ToolOutputAdapter,
)

ROOT = Path(__file__).resolve().parents[1]
PRIORS = ROOT / "plugins" / "source_priors" / "expense.yaml"
EXAMPLE_TRACE = ROOT / "docs" / "examples" / "audit_trace.example.json"

RECEIVED = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
EXTRACTED = datetime(2026, 12, 1, 8, 0, 5, tzinfo=UTC)

RECEIPT = (
    "Example Hotel Berlin\n"
    "Receipt no. R-88213\n"
    "Date: 2026-11-28\n"
    "Guest: J. Doe\n"
    "Room, 2 nights: 380.00 EUR\n"
    "City tax: 32.50 EUR\n"
    "Total: 412.50 EUR\n"
    "Paid by card ****4421\n"
)
EXPENSE_ROW = {
    "claim_id": CASE_ID_2,
    "employee_id": "E-1042",
    "category": "lodging",
    "amount": 412.5,
    "currency": "EUR",
    "submitted_at": "2026-11-30",
}
APPROVAL_URL = f"https://approvals.example.com/api/v1/requests/{CASE_ID_2}"
APPROVAL_BODY = (
    '{"request_id": "EXP-0002", "approver": "M-0077", '
    '"decision": "approved", "decided_at": "2026-11-30T16:20:00Z"}'
)
FX_OUTPUT = {"from": "EUR", "to": "USD", "amount": 412.5, "rate": 1.08, "result": 445.5}


def ingest_case(store: SqlEvidenceStore) -> tuple[dict[str, str], tuple[Extraction, ...]]:
    """Run the four raw records through their adapters into ``store``.

    Returns the references the agent is given (as a retrieval tool would) and the
    extractions themselves.
    """
    text = TextDocumentAdapter()
    receipt = text.extract(
        text.record(
            RECEIPT,
            source_type="receipt",
            case_id=CASE_ID_2,
            issuer="Example Hotel Berlin",
            received_at=RECEIVED,
            uri=f"store://{CASE_ID_2}/receipt.txt",
        ),
        extracted_at=EXTRACTED,
    )
    rows = DbRowAdapter("expense_claims", ["claim_id"])
    row = rows.extract(
        rows.record(EXPENSE_ROW, case_id=CASE_ID_2, received_at=RECEIVED, issuer="expense-db"),
        extracted_at=EXTRACTED,
    )
    api = ApiResponseAdapter("api.approvals")
    approval = api.extract(
        api.record(
            method="GET",
            url=APPROVAL_URL,
            status=200,
            body=APPROVAL_BODY,
            case_id=CASE_ID_2,
            received_at=RECEIVED,
            issuer="approvals-service",
        ),
        extracted_at=EXTRACTED,
    )
    tool = ToolOutputAdapter("currency.convert")
    fx = tool.extract(
        tool.record(FX_OUTPUT, case_id=CASE_ID_2, received_at=RECEIVED),
        extracted_at=EXTRACTED,
    )
    extractions = (receipt, row, approval, fx)
    for extraction in extractions:
        store.ingest(extraction)
    refs = {
        "receipt_total": receipt.by_content("Total:").id,
        "db_amount": row.by_pointer("/amount").id,
        "approval_decision": approval.by_pointer("/body/decision").id,
        "fx_rate": fx.by_pointer("/rate").id,
        "fx_source": fx.source.id,
        "fx_output_hash": fx.source.content_hash,
    }
    return refs, extractions


@dataclass(frozen=True)
class DemoRun:
    extractions: tuple[Extraction, ...]
    registry: SourceRegistry
    result: AuditedDecision
    graph: nx.MultiDiGraph
    lineages: tuple[ClaimLineage, ...]
    index_ok: bool

    @property
    def raw_ok(self) -> bool:
        """Every resolvable citation of every claim re-reads from its raw source."""
        leaves = [leaf for lin in self.lineages for leaf in lin.leaves() if leaf.resolved]
        return bool(leaves) and all(
            leaf.raw is not None and leaf.raw.status is RawStatus.VERIFIED for leaf in leaves
        )


def run(db: Database) -> DemoRun:
    store = SqlEvidenceStore(db)
    registry = SourceRegistry.from_yaml(PRIORS)
    registry.save(db)
    refs, extractions = ingest_case(store)
    pipeline = default_pipeline(store, clock=lambda: EXTRACTED)
    result = pipeline.audit(propose_from(refs))
    repo = GraphRepository(db)
    graph = repo.save(result.trace)
    lineages = tuple(
        lineage(graph, cid, raw=store, registry=registry)
        for cid in claim_ids(graph)
        if graph.nodes[cid]["kind"] == "clm"
    )
    return DemoRun(
        extractions, registry, result, graph, lineages, repo.verify_index(result.trace_id)
    )


def _ingestion_summary(demo: DemoRun) -> str:
    lines = ["== 1. Ingestion: raw records -> adapters -> SQLite evidence store"]
    for x in demo.extractions:
        prior = demo.registry.prior(x.source.source_type)
        lines.append(
            f"   {x.source.source_type:<22} {x.adapter + '@' + x.adapter_version:<20} "
            f"{x.source.id}  {len(x.evidence)} evidence item(s), prior {prior.prior} "
            f"(mean {prior.prior.mean:.2f})"
        )
    lines.append(f"   source priors {demo.registry.version} (hand-set, not learned)")
    return "\n".join(lines)


def _audit_summary(demo: DemoRun) -> str:
    v = demo.result.trace.verdict
    blockers = ", ".join(f"{b.code.value}({b.subject or '-'})" for b in v.blockers) or "none"
    return "\n".join(
        [
            "== 2. Audit (default pipeline over the SQL store, no verification pack)",
            f"   trace {demo.result.trace_id}: agent proposed {v.proposed_decision.value}, "
            f"verdict {v.code.name}",
            f"   blockers: {blockers}",
        ]
    )


def show_example(full: bool) -> str:
    """The fully verified example trace: real supports/contradicts edges."""
    trace = AuditTrace.model_validate_json(EXAMPLE_TRACE.read_text(encoding="utf-8"))
    g = build_graph(trace)
    lines = [
        "== Example trace (hand-written, fully verified; no raw content in this store)",
        render_graph(g, structural=full),
        "",
        "   Evidence for / against each claim:",
        *(render_for_against(evidence_for_against(g, c)) for c in claim_ids(g)),
        "",
        "   Lineage of the derived observation obs_dti:",
        render_lineage(lineage(g, "obs_dti"), indent="   "),
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="SQLite file to keep (default: in memory)")
    parser.add_argument("--example", action="store_true", help="also show the example trace")
    parser.add_argument("--full", action="store_true", help="list structural edges too")
    parser.add_argument("--json", action="store_true", help="print the graph as node-link JSON")
    args = parser.parse_args(argv)

    with Database.at(args.db) if args.db else Database() as db:
        demo = run(db)

    if args.json:
        print(to_node_link_json(demo.graph))
        return 0 if demo.raw_ok and demo.index_ok else 1

    print(_ingestion_summary(demo))
    print()
    print(_audit_summary(demo))
    print()
    print("== 3. Evidence graph of the proposal")
    print(render_graph(demo.graph, structural=args.full))
    print()
    print("== 4. Lineage: every agent claim -> evidence -> source -> raw bytes")
    for lin in demo.lineages:
        print(render_lineage(lin, indent="   "))
    print()
    print("== 5. Evidence for / against each agent claim")
    for lin in demo.lineages:
        print(render_for_against(evidence_for_against(demo.graph, lin.claim_id)))
    if args.example:
        print()
        print(show_example(args.full))

    print()
    print(f"Every resolvable citation re-reads from raw content: {demo.raw_ok}")
    print(f"Stored graph index matches the stored trace:        {demo.index_ok}")
    return 0 if demo.raw_ok and demo.index_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
