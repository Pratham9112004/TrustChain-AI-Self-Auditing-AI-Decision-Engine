"""Small builders for engine, SDK and API tests (contract objects, a store, a context)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from core.contracts import (
    Claim,
    DecisionProposal,
    Evidence,
    PolicyRule,
    Provenance,
    Rationale,
    Source,
    Task,
    ThresholdRule,
    ToolCall,
    content_hash,
)
from core.engine import (
    ARTIFACT_SLOTS,
    ArtifactRecord,
    AuditContext,
    InMemoryArtifactStore,
    InMemoryEvidenceStore,
    default_pipeline,
)
from core.engine.artifacts import INPUTS_STAGE, step_slot
from core.engine.pipeline import component_versions
from core.engine.stages import default_stages

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
CASE = "C-1"


def fixed_clock() -> datetime:
    return T0


def source(sid: str = "src_1", case_id: str | None = CASE) -> Source:
    return Source(
        id=sid,
        source_type="record",
        case_id=case_id,
        received_at=T0,
        content_hash=content_hash(f"raw {sid}"),
    )


def evidence(eid: str = "ev_1", source_id: str = "src_1", content: str = "amount: 10") -> Evidence:
    return Evidence(
        id=eid,
        content=content,
        content_hash=content_hash(content),
        provenance=Provenance(
            source_id=source_id,
            locator="field:amount",
            extraction_method="structured_field",
            extractor="test",
            extractor_version="1.0.0",
            extracted_at=T0,
        ),
    )


def claim(cid: str, *evidence_ids: str, field: str = "x.amount", **kw: Any) -> Claim:
    return Claim(id=cid, field=field, value=kw.pop("value", 10), evidence_ids=evidence_ids, **kw)


def proposal(
    claims: Iterable[Claim] = (),
    *,
    extra_refs: Iterable[str] = (),
    cites: Iterable[str] = (),
    tool_calls: Iterable[ToolCall] = (),
    decision: str = "approve",
    case_id: str = CASE,
    pid: str = "prop_1",
) -> DecisionProposal:
    claims = tuple(claims)
    refs = dict.fromkeys([*(e for c in claims for e in c.evidence_ids), *extra_refs])
    cites = tuple(cites)
    return DecisionProposal(
        id=pid,
        agent_id="test-agent",
        agent_version="1.0.0",
        task=Task(kind="demo", case_id=case_id),
        proposed_decision=decision,
        claims=claims,
        evidence_refs=tuple(refs),
        tool_calls=tuple(tool_calls),
        rationale=Rationale(text="Because.", cited_ids=cites),
        submitted_at=T0,
    )


def rule(rid: str = "rule_max_x", on_missing: str = "escalate") -> PolicyRule:
    return ThresholdRule(
        id=rid,
        version="1.0.0",
        description="x must not exceed 100.",
        field="x.amount",
        operator="le",
        operand=100,
        severity="hard",
        on_fail="deny",
        on_missing=on_missing,
    )


def store(*records: Source | Evidence) -> InMemoryEvidenceStore:
    s = InMemoryEvidenceStore()
    for r in records:
        if isinstance(r, Source):
            s.add_source(r)
        else:
            s.add_evidence(r)
    return s


def standard_store() -> InMemoryEvidenceStore:
    """src_1/ev_1 in case C-1, src_other/ev_other in another case, src_shared/ev_shared."""
    return store(
        source("src_1"),
        evidence("ev_1"),
        source("src_other", case_id="C-2"),
        evidence("ev_other", "src_other"),
        source("src_shared", case_id=None),
        evidence("ev_shared", "src_shared", content="rate: 0.05"),
    )


def context(
    p: DecisionProposal,
    s: InMemoryEvidenceStore | None = None,
    rules: Iterable[PolicyRule] = (),
    **artifacts: Any,
) -> AuditContext:
    return AuditContext(
        proposal=p,
        proposal_hash=p.content_hash(),
        store=s if s is not None else standard_store(),
        policy_rules=tuple(rules),
        component_versions=component_versions(default_stages(), "test@1.0.0"),
        run_id="run_test",
        started_at=T0,
        clock=fixed_clock,
        **artifacts,
    )


def stored(ctx: AuditContext) -> AuditContext:
    """``ctx`` with its inputs, artifacts and steps written to a fresh artifact store, as
    the pipeline would have, so the trace assembler can run on it directly."""
    artifacts = InMemoryArtifactStore()
    receipts: dict[str, str] = {}

    def keep(seq: int, stage: str, slot: str, value: Any) -> None:
        record = ArtifactRecord.of(ctx.run_id, seq, stage, slot, value)
        artifacts.put(record)
        receipts[slot] = record.content_hash

    for slot in ("proposal", "policy_rules", "component_versions", "self_consistency"):
        keep(0, INPUTS_STAGE, slot, getattr(ctx, slot))
    for slot in sorted(ARTIFACT_SLOTS - {"trace"}):
        if (value := getattr(ctx, slot)) is not None:
            keep(1, "test", slot, value)
    for step in ctx.steps:
        keep(step.order, "test", step_slot(step.order), step)
    return replace(ctx, artifacts=artifacts, receipts=receipts)


def pipeline(s: InMemoryEvidenceStore | None = None, rules: Iterable[PolicyRule] = ()):
    return default_pipeline(
        s if s is not None else standard_store(), policy_rules=tuple(rules), clock=fixed_clock
    )
