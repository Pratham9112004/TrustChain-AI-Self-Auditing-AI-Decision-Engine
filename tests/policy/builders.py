"""Hand-built audit states for the policy, conflict and missing-information logic.

A ``Case`` collects sources, evidence, the auditor's observations and the agent's claims
with their verifications, then hands out the inputs the pure functions take. Each
observation gets its own evidence item in a source of the given type, so tests can say
"the receipt says 430.5 and the expense DB says 400" in one line each.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.contracts import (
    Claim,
    ClaimVerification,
    Decision,
    DecisionProposal,
    Evidence,
    EvidenceQuote,
    Rationale,
    Source,
    Task,
    ToolCall,
    content_hash,
)
from core.evidence.reliability import SourceRegistry
from core.verification.usable import UsableClaims

T0 = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[2]
POLICY_PACKS = ROOT / "plugins" / "policy_packs"
VERIFICATION_PACKS = ROOT / "plugins" / "verification_packs"
PRIORS = ROOT / "plugins" / "source_priors"
HASH = "sha256:" + "0" * 64

#: receipt 0.8, expense DB 0.9, approvals API 0.95; 'scan' is undeclared (default 0.5).
REGISTRY = SourceRegistry.from_mapping(
    {
        "priors": {
            "receipt": {"alpha": 8, "beta": 2},
            "db": {"alpha": 18, "beta": 2},
            "api": {"alpha": 19, "beta": 1},
        }
    }
)


@dataclass
class Case:
    case_id: str = "C-1"
    decision: Decision = Decision.APPROVE
    sources: dict[str, Source] = field(default_factory=dict)
    evidence: list[Evidence] = field(default_factory=list)
    observations: list[Claim] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    verifications: list[ClaimVerification] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)

    # ------------------------------------------------------------------ records

    def source(self, sid: str, stype: str) -> str:
        if sid not in self.sources:
            self.sources[sid] = Source(
                id=sid,
                source_type=stype,
                case_id=self.case_id,
                received_at=T0,
                content_hash=content_hash(f"raw {sid}"),
            )
        return sid

    def excerpt(self, eid: str, sid: str, content: str) -> Evidence:
        ev = Evidence(
            id=eid,
            content=content,
            content_hash=content_hash(content),
            provenance={
                "source_id": sid,
                "locator": "line=1",
                "extraction_method": "rule_based",
                "extractor": "test",
                "extractor_version": "1",
                "extracted_at": T0,
            },
        )
        self.evidence.append(ev)
        return ev

    def obs(
        self,
        oid: str,
        fld: str,
        value: Any,
        *,
        source: str = "src_receipt",
        stype: str = "receipt",
        unit: str | None = None,
    ) -> Claim:
        """An observation read from its own excerpt of ``source``."""
        sid = self.source(source, stype)
        ev = self.excerpt(f"ev_{oid.removeprefix('obs_')}", sid, f"{fld}: {value}")
        o = Claim(id=oid, field=fld, value=value, unit=unit, evidence_ids=(ev.id,))
        self.observations.append(o)
        return o

    def derived(self, oid: str, fld: str, value: Any, inputs: list[str]) -> Claim:
        o = Claim(id=oid, field=fld, value=value, derived_from=tuple(inputs), derivation="d_v1")
        self.observations.append(o)
        return o

    def agent(
        self,
        cid: str,
        fld: str,
        value: Any,
        *,
        unit: str | None = None,
        checked_against: str | None = None,
        quoted_from: tuple[str, str] | None = None,
        status: str = "supported",
    ) -> Claim:
        """An agent claim; SUPPORTED by an observation (``checked_against``), by a verbatim
        quote of a new excerpt (``quoted_from`` = (source id, source type)), or neither."""
        evidence_ids: tuple[str, ...] = ()
        observation_ids: tuple[str, ...] = ()
        citations: tuple[EvidenceQuote, ...] = ()
        if checked_against is not None:
            obs = next(o for o in self.observations if o.id == checked_against)
            evidence_ids, observation_ids = obs.evidence_ids, (obs.id,)
        elif quoted_from is not None:
            sid = self.source(*quoted_from)
            text = f"{value}"
            ev = self.excerpt(f"ev_q_{cid.removeprefix('clm_')}", sid, f"says {text}")
            evidence_ids = (ev.id,)
            citations = (EvidenceQuote(evidence_id=ev.id, start=5, end=5 + len(text), quote=text),)
        c = Claim(id=cid, field=fld, value=value, unit=unit, evidence_ids=evidence_ids)
        self.claims.append(c)
        decisive = status != "unsupported"
        self.verifications.append(
            ClaimVerification(
                id=f"cv_{cid.removeprefix('clm_')}",
                claim_id=cid,
                status=status,
                reason=None if decisive else "citation_silent",
                layer="deterministic",
                observation_ids=observation_ids if decisive else (),
                citations=citations if decisive else (),
                checked_evidence_ids=evidence_ids,
                method="test",
                method_version="1",
                explanation="Test.",
            )
        )
        return c

    def tool(self, tid: str, tool: str) -> None:
        self.tool_calls.append(ToolCall(id=tid, tool=tool, called_at=T0, status="ok"))

    # ------------------------------------------------------------------ inputs

    def proposal(self) -> DecisionProposal:
        refs = tuple(dict.fromkeys(e for c in self.claims for e in c.evidence_ids))
        return DecisionProposal(
            id="prop_t",
            agent_id="test-agent",
            agent_version="1",
            task=Task(kind="demo", case_id=self.case_id),
            proposed_decision=self.decision,
            claims=tuple(self.claims),
            evidence_refs=refs,
            tool_calls=tuple(self.tool_calls),
            rationale=Rationale(text="Because."),
            submitted_at=T0,
        )

    def usable(self) -> UsableClaims:
        return UsableClaims(
            self.proposal(),
            self.observations,
            self.verifications,
            self.evidence,
            self.sources.values(),
        )
