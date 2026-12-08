"""The labelled cases: raw records + an agent proposal + gold labels, per JSON file.

A case is built exactly the way production data arrives: every raw record goes through
the real format adapters into an evidence store, and the proposal cites the evidence IDs
those adapters produced. The gold label of a claim is what a careful human auditor would
conclude from the evidence *the claim cites*: supported, contradicted, or unsupported.
Gold labels describe the truth, not what the system is able to do; known-hard cases are
labelled honestly and expected to fail.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.contracts import Claim, DecisionProposal, Rationale, Task, VerificationStatus
from core.engine import InMemoryEvidenceStore
from core.evidence import Extraction
from plugins.adapters import (
    ApiResponseAdapter,
    DbRowAdapter,
    TextDocumentAdapter,
    ToolOutputAdapter,
)

RECEIVED = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
EXTRACTED = datetime(2026, 12, 1, 8, 0, 5, tzinfo=UTC)
SUBMITTED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


@dataclass(frozen=True)
class GoldClaim:
    claim_id: str
    field: str
    gold: VerificationStatus
    category: str


@dataclass(frozen=True)
class Case:
    case_id: str
    domain: str
    description: str
    store: InMemoryEvidenceStore
    proposal: DecisionProposal
    gold: tuple[GoldClaim, ...]
    gold_omissions: frozenset[str]


def _extract(spec: dict[str, Any], case_id: str) -> Extraction:
    adapter = spec["adapter"]
    if adapter == "text":
        a = TextDocumentAdapter()
        record = a.record(
            spec["text"],
            source_type=spec["source_type"],
            case_id=case_id,
            received_at=RECEIVED,
            issuer=spec.get("issuer"),
        )
        return a.extract(record, extracted_at=EXTRACTED)
    if adapter == "db_row":
        a = DbRowAdapter(spec["table"], spec["pk_columns"])
        return a.extract(
            a.record(spec["row"], case_id=case_id, received_at=RECEIVED), extracted_at=EXTRACTED
        )
    if adapter == "api_response":
        a = ApiResponseAdapter(spec["source_type"])
        record = a.record(
            method=spec["method"],
            url=spec["url"],
            status=spec["status"],
            body=spec["body"],
            case_id=case_id,
            received_at=RECEIVED,
        )
        return a.extract(record, extracted_at=EXTRACTED)
    if adapter == "tool_output":
        a = ToolOutputAdapter(spec["tool"])
        return a.extract(
            a.record(spec["output"], case_id=case_id, received_at=RECEIVED), extracted_at=EXTRACTED
        )
    raise ValueError(f"unknown adapter {adapter!r}")


def _cite(ref: dict[str, str], records: dict[str, Extraction]) -> str:
    if "ghost" in ref:
        return ref["ghost"]
    x = records[ref["record"]]
    if "pointer" in ref:
        return x.by_pointer(ref["pointer"]).id
    return x.by_content(ref["contains"]).id


def _proposal_id(case_id: str) -> str:
    return "prop_" + re.sub(r"[^a-z0-9]+", "_", case_id.lower()).strip("_")


def build_case(data: dict[str, Any]) -> Case:
    case_id = data["case_id"]
    store = InMemoryEvidenceStore()
    records: dict[str, Extraction] = {}
    for spec in data["records"]:
        x = _extract(spec, case_id)
        store.ingest(x)
        records[spec["key"]] = x

    claims: list[Claim] = []
    gold: list[GoldClaim] = []
    for c in data["claims"]:
        fields: dict[str, Any] = {
            "id": c["id"],
            "field": c["field"],
            "value": c["value"],
            "unit": c.get("unit"),
        }
        if "derived_from" in c:
            fields |= {"derived_from": tuple(c["derived_from"]), "derivation": c["derivation"]}
        else:
            fields["evidence_ids"] = tuple(_cite(r, records) for r in c["cites"])
        claims.append(Claim(**fields))
        gold.append(GoldClaim(c["id"], c["field"], VerificationStatus(c["gold"]), c["category"]))

    refs = tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids))
    cited = tuple(c.id for c in claims)
    proposal = DecisionProposal(
        id=_proposal_id(case_id),
        agent_id="eval-agent",
        agent_version="1.0.0",
        task=Task(kind=data["task_kind"], case_id=case_id),
        proposed_decision=data.get("proposed_decision", "approve"),
        claims=tuple(claims),
        evidence_refs=refs,
        rationale=Rationale(
            text="Decision based on " + ", ".join(f"[{c}]" for c in cited) + "."
            if cited
            else "No claims.",
            cited_ids=cited,
        ),
        submitted_at=SUBMITTED,
    )
    return Case(
        case_id=case_id,
        domain=data["domain"],
        description=data["description"],
        store=store,
        proposal=proposal,
        gold=tuple(gold),
        gold_omissions=frozenset(data["gold_omissions"]),
    )


def load_cases(directory: Path) -> tuple[Case, ...]:
    """Every ``<directory>/<group>/*.json`` case, in path order."""
    paths = sorted(directory.glob("*/*.json"))
    return tuple(build_case(json.loads(p.read_text(encoding="utf-8"))) for p in paths)
