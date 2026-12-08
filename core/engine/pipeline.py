"""AuditPipeline: runs the audit stages in a fixed order and records the reasoning path.

Responsibilities kept in the pipeline, not in the stages (ADR-013):

- **Order.** Stages must follow the order of ``StepKind`` (resolve, observe, verify,
  omissions, conflicts, policy, completeness, predict, confidence, decide), and the
  trace assembler must come last. A misordered pipeline is rejected when it is built,
  not at audit time.
- **Ownership.** Every artifact slot is filled by at most one stage, and a stage may only
  fill the slots it declares. A later stage can't overwrite an earlier finding.
- **Steps.** The pipeline creates each ``AuditStep`` from the stage's actual output, so
  every finding is produced by exactly one step by construction.
- **Versions and run metadata.** ``ComponentVersions`` comes from the stages' declared
  versions, the verification and policy packs selected for the task kind, and the
  source priors; ``RunInfo`` (random run ID, wall clock) is the only non-replayable part.
- **Storage.** The audit's inputs, then every stage's artifacts and step, are written to
  an ``ArtifactStore`` as they are produced, and the pipeline keeps a receipt (content
  hash) of each. The trace assembler builds the trace from the store alone (ADR-033).
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any

from core.contracts import (
    AuditedDecision,
    AuditStep,
    ComponentVersions,
    DecisionProposal,
    IdPrefix,
    PolicyRule,
    SelfConsistency,
    StepKind,
    canonical_json,
    make_id,
)
from core.contracts.hashing import sha256_hex
from core.engine.artifacts import (
    INPUTS_STAGE,
    ArtifactRecord,
    ArtifactStore,
    InMemoryArtifactStore,
    step_slot,
)
from core.engine.context import ARTIFACT_SLOTS, AuditContext
from core.engine.stage import Stage, StageContractError
from core.engine.stages import default_stages
from core.engine.store import EvidenceStore
from core.evidence.reliability import SourceRegistry
from core.explain import Summarizer
from core.policy.pack import PolicyPack, PolicyRegistry
from core.review import LLMReviewer
from core.verification.freetext import FreeTextVerifier
from core.verification.pack import PackRegistry, VerificationPack

#: Version of the pipeline mechanics. The stage versions are appended as a fingerprint.
AUDITOR_VERSION = "0.1.0"

_KIND_ORDER = {kind: i for i, kind in enumerate(StepKind)}


class PipelineConfigError(ValueError):
    """The stage list breaks an ordering or ownership rule."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def check_stages(stages: Sequence[Stage]) -> None:
    """Raise PipelineConfigError unless ``stages`` form a valid audit pipeline."""
    if not stages:
        raise PipelineConfigError("a pipeline needs at least a decide stage and a trace stage")
    owner: dict[str, str] = {}
    for s in stages:
        unknown = s.writes - ARTIFACT_SLOTS
        if unknown:
            raise PipelineConfigError(f"stage {s.name} writes unknown slots {sorted(unknown)}")
        for slot in s.writes:
            if slot in owner:
                raise PipelineConfigError(
                    f"slot '{slot}' is written by both {owner[slot]} and {s.name}"
                )
            owner[slot] = s.name

    *steps, last = stages
    if last.step_kind is not None or "trace" not in last.writes:
        raise PipelineConfigError("the last stage must be the trace assembler (no step kind)")
    kinds = [s.step_kind for s in steps]
    if any(k is None for k in kinds):
        raise PipelineConfigError("only the last stage may run without a step kind")
    ranks = [_KIND_ORDER[k] for k in kinds if k is not None]
    if any(a >= b for a, b in pairwise(ranks)):
        raise PipelineConfigError(
            "stages must follow StepKind order, each kind at most once: "
            + " -> ".join(str(k) for k in kinds)
        )
    if StepKind.DECIDE not in kinds:
        raise PipelineConfigError("the pipeline has no decide stage")


def component_versions(stages: Sequence[Stage], policy_pack: str) -> ComponentVersions:
    """Versions of everything that can change a verdict (principle 5 / ADR-010)."""
    by_kind = {s.step_kind: s for s in stages}

    def tag(kind: StepKind) -> str:
        s = by_kind.get(kind)
        return f"{s.name}@{s.version}" if s is not None else "none"

    fingerprint = sha256_hex(canonical_json([[s.name, s.version] for s in stages]))[:12]
    return ComponentVersions(
        auditor=f"{AUDITOR_VERSION}+{fingerprint}",
        policy_pack=policy_pack,
        verifier=tag(StepKind.VERIFY_CLAIMS),
        confidence=tag(StepKind.ASSESS_CONFIDENCE),
        llm=getattr(by_kind.get(StepKind.VERIFY_CLAIMS), "component_tag", None),
        reviewer=getattr(by_kind.get(StepKind.REVIEW), "component_tag", None),
        summarizer=getattr(stages[-1], "summarizer_tag", None) if stages else None,
    )


def _node_ids(values: Iterable[Any]) -> tuple[str, ...]:
    """IDs of the graph nodes among a stage's artifacts (records with an ``id``)."""
    out: list[str] = []
    for value in values:
        items = value if isinstance(value, tuple) else (value,)
        out += [nid for x in items if isinstance(nid := getattr(x, "id", None), str)]
    return tuple(out)


def _dedupe(ids: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(ids))


class AuditPipeline:
    def __init__(
        self,
        stages: Sequence[Stage],
        store: EvidenceStore,
        *,
        policy_rules: Sequence[PolicyRule] = (),
        policy_pack: str = "none@0.0.0",
        policies: PolicyRegistry | None = None,
        packs: PackRegistry | None = None,
        reliability: SourceRegistry | None = None,
        clock: Callable[[], datetime] = _utcnow,
        artifacts: ArtifactStore | None = None,
    ) -> None:
        """``policies`` selects a policy pack per task kind; ``policy_rules`` (with the
        ``policy_pack`` label) is a fixed rule set for every task. Not both.

        ``artifacts`` keeps every audit's stored artifacts (e.g. ``SqlArtifactStore``);
        without it each audit gets a fresh in-memory store, dropped when it finishes."""
        if policies is not None and policy_rules:
            raise PipelineConfigError("give either a policy registry or fixed policy_rules")
        self._stages = tuple(stages)
        check_stages(self._stages)
        self._store = store
        self._policy_rules = tuple(policy_rules)
        self._policies = policies
        self._packs = packs or PackRegistry()
        self._reliability = reliability or SourceRegistry()
        self._clock = clock
        self._artifacts = artifacts
        self.component_versions = component_versions(self._stages, policy_pack).model_copy(
            update={"source_priors": self._reliability.version}
        )

    @property
    def stages(self) -> tuple[Stage, ...]:
        return self._stages

    @property
    def reliability(self) -> SourceRegistry:
        return self._reliability

    def with_reliability(self, reliability: SourceRegistry) -> AuditPipeline:
        """The same pipeline (stages, store, packs, clock) weighing sources by ``reliability``,
        e.g. the posteriors a learning loop produced. This pipeline is left unchanged."""
        clone = copy.copy(self)
        clone._reliability = reliability
        clone.component_versions = self.component_versions.model_copy(
            update={"source_priors": reliability.version}
        )
        return clone

    def pack_for(self, task_kind: str) -> VerificationPack | None:
        """The verification pack an audit of this task kind reads its evidence with."""
        return self._packs.for_task(task_kind)

    def policy_for(self, task_kind: str) -> PolicyPack | None:
        """The policy pack an audit of this task kind is judged by, if any."""
        return self._policies.for_task(task_kind) if self._policies is not None else None

    def versions_for(self, task_kind: str) -> ComponentVersions:
        """The component versions an audit of this task kind records (packs included)."""
        versions = self.component_versions
        pack = self._packs.for_task(task_kind)
        if pack is not None:
            versions = versions.model_copy(update={"verification_pack": pack.version})
        if self._policies is not None and (policy := self._policies.for_task(task_kind)):
            versions = versions.model_copy(update={"policy_pack": policy.version})
        return versions

    def audit(
        self,
        proposal: DecisionProposal,
        samples: Sequence[DecisionProposal] = (),
        *,
        consistency: SelfConsistency | None = None,
    ) -> AuditedDecision:
        """Audit one proposal. Same proposal + samples + store + versions => same replay view.

        ``samples`` are optional re-runs of the same agent on the same task (sampled at
        temperature > 0); they feed the confidence ``agreement`` component and are part
        of the input fingerprint. A sample from another agent or task raises
        ``SampleMismatchError``. ``consistency`` gives the samples as already recorded
        (a replay of a trace has only the record, not the sample proposals); not both.
        """
        if samples and consistency is not None:
            raise ValueError("give the samples or their recorded consistency, not both")
        if samples:
            consistency = SelfConsistency.from_proposals(proposal, samples)
        proposal_hash = proposal.content_hash()
        pack = self._packs.for_task(proposal.task.kind)
        policy = self._policies.for_task(proposal.task.kind) if self._policies else None
        versions = self.versions_for(proposal.task.kind)
        rules = policy.rules if policy is not None else self._policy_rules
        run_id = f"run_{uuid.uuid4().hex}"
        store = self._artifacts if self._artifacts is not None else InMemoryArtifactStore()
        receipts: dict[str, str] = {}

        def keep(seq: int, stage: str, slot: str, value: Any) -> None:
            record = ArtifactRecord.of(run_id, seq, stage, slot, value)
            store.put(record)
            receipts[slot] = record.content_hash

        for slot, value in (
            ("proposal", proposal),
            ("policy_rules", rules),
            ("component_versions", versions),
            ("self_consistency", consistency),
        ):
            keep(0, INPUTS_STAGE, slot, value)
        ctx = AuditContext(
            proposal=proposal,
            proposal_hash=proposal_hash,
            store=self._store,
            policy_rules=rules,
            component_versions=versions,
            pack=pack,
            policy=policy,
            reliability=self._reliability,
            self_consistency=consistency,
            run_id=run_id,
            started_at=self._clock(),
            clock=self._clock,
            artifacts=store,
            receipts=dict(receipts),
        )
        for order, stage in enumerate(self._stages, start=1):
            out = stage.run(ctx)
            undeclared = set(out.updates) - stage.writes
            if undeclared:
                raise StageContractError(
                    f"stage {stage.name} returned undeclared slots {sorted(undeclared)}"
                )
            changes: dict[str, Any] = dict(out.updates)
            for slot, value in out.updates.items():
                if slot != "trace":  # the trace is assembled from the others, not stored here
                    keep(order, stage.name, slot, value)
            if stage.step_kind is not None:
                step = AuditStep(
                    id=make_id(IdPrefix.STEP, proposal_hash, order, stage.step_kind.value),
                    order=order,
                    kind=stage.step_kind,
                    summary=out.summary,
                    inputs=_dedupe(out.inputs),
                    outputs=_node_ids(out.updates.values()),
                )
                changes["steps"] = (*ctx.steps, step)
                keep(order, stage.name, step_slot(order), step)
            ctx = replace(ctx, **changes, receipts=dict(receipts))

        if ctx.trace is None:
            raise StageContractError(f"stage {self._stages[-1].name} did not produce a trace")
        return AuditedDecision.from_trace(ctx.trace)


def default_pipeline(
    store: EvidenceStore,
    *,
    policy_rules: Sequence[PolicyRule] = (),
    policy_pack: str = "none@0.0.0",
    policies: PolicyRegistry | None = None,
    packs: PackRegistry | None = None,
    reliability: SourceRegistry | None = None,
    free_text: FreeTextVerifier | None = None,
    summarizer: Summarizer | None = None,
    reviewer: LLMReviewer | None = None,
    clock: Callable[[], datetime] = _utcnow,
    artifacts: ArtifactStore | None = None,
) -> AuditPipeline:
    """The default stages (see core/engine/stages/). Without ``packs`` the verifier has no
    field maps or derivations; without ``free_text`` it has no Layer 2; without
    ``policies`` (or fixed ``policy_rules``) there are no rules; without ``reliability``
    every source weighs the same, so no conflict can be resolved; without ``summarizer``
    the plain-language summary comes from the template; without ``reviewer`` there is no
    review step (ADR-055)."""
    return AuditPipeline(
        default_stages(free_text=free_text, summarizer=summarizer, reviewer=reviewer),
        store,
        policy_rules=policy_rules,
        policy_pack=policy_pack,
        policies=policies,
        packs=packs,
        reliability=reliability,
        clock=clock,
        artifacts=artifacts,
    )
