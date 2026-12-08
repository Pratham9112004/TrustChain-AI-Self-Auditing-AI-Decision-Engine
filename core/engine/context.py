"""AuditContext: everything one audit knows at a given point in the pipeline.

The context is immutable. Each stage reads it and returns new artifacts; the pipeline
then makes a *new* context with those artifacts added (``dataclasses.replace``). No stage
can change or remove what an earlier stage produced.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

from core.contracts import (
    AuditStep,
    AuditTrace,
    Claim,
    ClaimVerification,
    ComponentVersions,
    ConfidenceBreakdown,
    Conflict,
    DecisionProposal,
    Evidence,
    MissingInfo,
    Omission,
    PolicyResult,
    PolicyRule,
    ReviewFinding,
    SelfConsistency,
    Source,
    Verdict,
)
from core.engine.artifacts import ArtifactStore, InMemoryArtifactStore
from core.engine.store import EvidenceStore
from core.evidence.reliability import SourceRegistry
from core.policy.pack import PolicyPack
from core.verification.pack import VerificationPack

#: Context fields that stages may fill, each by exactly one stage (checked by the pipeline).
ARTIFACT_SLOTS = frozenset(
    {
        "sources",
        "evidence",
        "unresolved_refs",
        "observations",
        "verifications",
        "omissions",
        "conflicts",
        "policy_results",
        "missing_info",
        "review_findings",
        "confidence",
        "verdict",
        "trace",
    }
)


@dataclass(frozen=True)
class AuditContext:
    # ---- fixed when the audit starts
    proposal: DecisionProposal
    proposal_hash: str
    store: EvidenceStore
    policy_rules: tuple[PolicyRule, ...]
    component_versions: ComponentVersions
    run_id: str
    started_at: datetime
    clock: Callable[[], datetime]
    #: The domain verification pack for this task kind, if any (selected by the pipeline).
    pack: VerificationPack | None = None
    #: The policy pack the rules came from, if any (selected by the pipeline).
    policy: PolicyPack | None = None
    #: Source reliability priors used to weigh conflicting evidence and score confidence.
    reliability: SourceRegistry = field(default_factory=SourceRegistry)
    #: Re-runs of the agent submitted with the proposal (self-consistency), if any.
    self_consistency: SelfConsistency | None = None

    # ---- artifacts, filled by stages in pipeline order
    sources: tuple[Source, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    unresolved_refs: tuple[str, ...] = ()
    observations: tuple[Claim, ...] = ()
    verifications: tuple[ClaimVerification, ...] = ()
    omissions: tuple[Omission, ...] = ()
    conflicts: tuple[Conflict, ...] = ()
    policy_results: tuple[PolicyResult, ...] = ()
    missing_info: tuple[MissingInfo, ...] = ()
    review_findings: tuple[ReviewFinding, ...] = ()
    confidence: ConfidenceBreakdown | None = None
    verdict: Verdict | None = None
    trace: AuditTrace | None = None

    # ---- the reasoning path; only the pipeline appends to it
    steps: tuple[AuditStep, ...] = ()

    # ---- where the pipeline stores every input and artifact as it is produced (ADR-033)
    artifacts: ArtifactStore = field(default_factory=InMemoryArtifactStore)
    #: slot -> content hash taken when the pipeline stored it; only the pipeline adds to it
    receipts: Mapping[str, str] = field(default_factory=dict)

    @property
    def case_id(self) -> str:
        return self.proposal.task.case_id
