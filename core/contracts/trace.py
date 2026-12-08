"""AuditTrace: the self-contained, machine-readable record of one audit (deliverable 4).

A trace is a *bundle*. It embeds the agent's proposal exactly as submitted, every store
record the auditor resolved, the auditor's own observations and findings, the policy
rules as evaluated, the ordered audit steps, and the verdict. Nodes refer to each other
only by ID (ADR-004). On construction the trace checks that:

1. node IDs are unique, and the trace is bound to its inputs by hash
   (``proposal_hash``, ``input_fingerprint``);
2. every reference the *auditor* makes resolves; every reference the *agent* makes
   either resolves or is listed in ``unresolved_refs`` -- exactly those (ADR-006);
3. every agent claim is verified exactly once, against all of its resolvable citations,
   and every evidence quote a verification rests on re-reads exactly from that evidence;
4. policy, predictions and conflicts use only auditor observations or SUPPORTED
   agent claims -- never an unverified assertion;
5. every omission is about a field no agent claim covers, backed by observations of it;
6. every policy result fits its rule's kind, and the evidence it lists is exactly the
   evidence its claims rest on; forbidden-rule results are recomputed outright;
7. the missing-information ranking (what each item would clear, whether it alone would
   unblock, the order) is recomputed from the findings and the verdict;
8. every auditor finding is produced by exactly one audit step, the steps form an
   ordered DAG, and a single final DECIDE step outputs the verdict;
9. the verdict's blockers and warnings equal the ones recomputed from the graph, so
   the verdict code (see ``verdict.py``) follows from the real findings;
10. the confidence breakdown is the one its method computes from the trace itself:
    every component, weight and ref, and the overall value (ADR-029);
11. the plain-language summary, if present, cites only nodes of this trace, cites the
    verdict and every blocker subject, and names the verdict code (ADR-034).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from enum import StrEnum
from typing import Annotated, Literal, NamedTuple

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from core.contracts.action import action_matches
from core.contracts.assessment import Prediction
from core.contracts.common import SCHEMA_VERSION, ContentHash, Contract, NonEmptyText, Version
from core.contracts.confidence import METHOD as CONFIDENCE_METHOD
from core.contracts.confidence import TOLERANCE, SelfConsistency, score_confidence
from core.contracts.evidence import Claim, Evidence, Source, derivation_cycles
from core.contracts.findings import (
    ClaimVerification,
    Conflict,
    MissingInfo,
    Omission,
    UnsupportedReason,
    VerificationLayer,
    VerificationStatus,
)
from core.contracts.hashing import canonical_json, content_hash
from core.contracts.ids import (
    AGENT_PREFIXES,
    AUDITOR_PREFIXES,
    STORE_PREFIXES,
    GraphNodeId,
    IdPrefix,
    RunId,
    StepId,
    TraceId,
    kind_of,
)
from core.contracts.lineage import claim_evidence
from core.contracts.policy import (
    EFFECT_WEIGHT,
    FIELD_RULE_KINDS,
    ActionRule,
    BasePolicyRule,
    ClaimIntegrityRule,
    ForbiddenRule,
    IntegrityCheck,
    PolicyResult,
    PolicyRule,
    PolicyStatus,
    RequiredEvidenceRule,
    RuleKind,
)
from core.contracts.proposal import DecisionProposal
from core.contracts.review import ReviewFinding
from core.contracts.summary import AuditSummary, SummaryFallback
from core.contracts.verdict import (
    Blocker,
    BlockerCode,
    Verdict,
    VerdictCode,
    VerdictWarning,
    compute_blockers,
    compute_warnings,
)


class StepKind(StrEnum):
    RESOLVE_REFERENCES = "resolve_references"  # fetch the case's sources/evidence from the store
    OBSERVE = "observe"  # auditor reads its own observations from evidence
    VERIFY_CLAIMS = "verify_claims"
    DETECT_OMISSIONS = "detect_omissions"  # material facts in the case file the agent left out
    DETECT_CONFLICTS = "detect_conflicts"
    EVALUATE_POLICY = "evaluate_policy"
    CHECK_COMPLETENESS = "check_completeness"
    REVIEW = "review"  # the independent reviewer's advisory concerns (ADR-055)
    PREDICT = "predict"
    ASSESS_CONFIDENCE = "assess_confidence"
    DECIDE = "decide"


class AuditStep(Contract):
    """One step of the audit's reasoning path. Steps form a DAG via earlier-step refs."""

    id: StepId
    order: int = Field(ge=0)
    kind: StepKind
    summary: NonEmptyText
    inputs: tuple[GraphNodeId, ...] = ()
    outputs: tuple[GraphNodeId, ...] = ()


class ComponentVersions(Contract):
    """Everything on the auditor side whose change could change the verdict (principle 5)."""

    auditor: Version
    policy_pack: Version = Field(description="Policy pack id@version, e.g. 'service_basic@1.0.0'.")
    verifier: Version
    confidence: Version
    verification_pack: Version | None = Field(
        default=None, description="Domain verification pack id@version, if one was used."
    )
    source_priors: Version | None = Field(
        default=None, description="Source reliability priors used to weigh conflicts."
    )
    extractor: Version | None = None
    risk_model: Version | None = None
    llm: str | None = Field(default=None, description="Model id + prompt version, if used.")
    reviewer: Annotated[str, StringConstraints(pattern=r"^\S{1,256}$")] | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="The independent reviewer: name@version+provider:model@prompt, if one ran.",
    )
    summarizer: Annotated[str, StringConstraints(pattern=r"^\S{1,256}$")] | None = Field(
        default=None,
        description=(
            "Who writes the plain-language summary: name@version, plus model, prompt "
            "version and fallback template for an LLM summarizer."
        ),
    )


class RunInfo(Contract):
    """Non-deterministic run metadata. Excluded when comparing replays (ADR-010)."""

    run_id: RunId
    started_at: AwareDatetime
    finished_at: AwareDatetime

    @model_validator(mode="after")
    def _ordered(self) -> RunInfo:
        if self.finished_at < self.started_at:
            raise ValueError("run finished before it started")
        return self


class EdgeRelation(StrEnum):
    # agent side (untrusted; may dangle into unresolved_refs)
    ASSERTS = "asserts"  # proposal -> agent claim
    REFERENCES = "references"  # proposal -> evidence (evidence_refs)
    CALLED = "called"  # proposal -> tool call
    PRODUCED = "produced"  # tool call -> source
    CITES = "cites"  # proposal / verdict -> any node (rationale citation)
    # provenance
    EXCERPT_OF = "excerpt_of"  # evidence -> source
    SUPPORTED_BY = "supported_by"  # claim -> evidence
    DERIVED_FROM = "derived_from"  # claim -> claim
    # auditor findings
    VERIFIES = "verifies"  # verification -> agent claim
    COMPARED_WITH = "compared_with"  # verification -> observation
    CHECKED = "checked"  # verification -> evidence
    BASED_ON = "based_on"  # omission -> observation
    EVALUATES = "evaluates"  # policy result -> rule
    USES = "uses"  # policy result / prediction -> claim
    RESTS_ON = "rests_on"  # policy result -> evidence its claims rest on
    JUDGED = "judged"  # policy result -> proposal / tool call / source it judged
    INVOLVES = "involves"  # conflict -> claim
    RESOLVED_TO = "resolved_to"  # conflict -> claim
    REQUIRED_BY = "required_by"  # missing info -> rule
    WOULD_CLEAR = "would_clear"  # missing info -> blocking finding it would clear
    CONCERNS = "concerns"  # review finding -> node it cites
    STEP_INPUT = "step_input"  # step -> any node
    STEP_OUTPUT = "step_output"  # step -> any node
    JUDGES = "judges"  # verdict -> proposal
    BLOCKED_BY = "blocked_by"  # verdict -> blocker subject node
    WARNED_BY = "warned_by"  # verdict -> warning subject node
    WEIGHED = "weighed"  # verdict -> node a confidence component refers to


class Edge(NamedTuple):
    source: str
    target: str
    relation: EdgeRelation


def compute_input_fingerprint(
    proposal_hash: str, sources: tuple[Source, ...], samples: Iterable[str] = ()
) -> str:
    """Hash identifying *what the auditor was given*. Same inputs -> same fingerprint.

    ``samples`` are the content hashes of self-consistency re-runs, if any; with none
    the fingerprint is the same as before they existed.
    """
    payload: dict[str, object] = {
        "proposal": proposal_hash,
        "sources": sorted([s.id, s.content_hash] for s in sources),
    }
    samples = sorted(samples)
    if samples:
        payload["samples"] = samples
    return content_hash(canonical_json(payload))


def forbidden_findings(
    rule: ForbiddenRule, proposal: DecisionProposal, sources: Iterable[Source]
) -> tuple[str, ...]:
    """What a forbidden rule finds, in order: the proposal (if its decision is forbidden),
    the tool calls of forbidden tools, then case sources of forbidden types."""
    out = [proposal.id] if proposal.proposed_decision in rule.decisions else []
    out += [t.id for t in proposal.tool_calls if t.tool in rule.tools]
    out += [s.id for s in sources if s.source_type in rule.source_types]
    return tuple(out)


def action_findings(rule: ActionRule, proposal: DecisionProposal) -> tuple[str, ...]:
    """What an action rule finds in the proposal's action (empty without an action)."""
    if proposal.action is None:
        return ()
    return action_matches(
        proposal.action,
        tools=rule.tools,
        command_patterns=rule.command_patterns,
        path_globs=rule.path_globs,
        outside_workspace=rule.outside_workspace,
        secret_patterns=rule.secret_patterns,
    )


def integrity_findings(
    rule: ClaimIntegrityRule, verifications: Iterable[ClaimVerification]
) -> tuple[str, ...]:
    """IDs of the verifications that prove an agent claim false by code, in order."""
    checks = set(rule.checks)
    out = []
    for v in verifications:
        contradicted = (
            v.status is VerificationStatus.CONTRADICTED
            and v.layer is VerificationLayer.DETERMINISTIC
        )
        misquoted = v.reason is UnsupportedReason.QUOTE_NOT_FOUND
        if (contradicted and IntegrityCheck.CONTRADICTED in checks) or (
            misquoted and IntegrityCheck.QUOTE_NOT_FOUND in checks
        ):
            out.append(v.id)
    return tuple(out)


def clearable_by(
    item: MissingInfo,
    policy_results: Iterable[PolicyResult],
    conflicts: Iterable[Conflict],
) -> frozenset[str]:
    """Findings that supplying ``item`` could clear: the results of the rules that need
    it, unresolved conflicts about its field, and the item itself."""
    out = {pr.id for pr in policy_results if pr.rule_id in item.required_by}
    out |= {c.id for c in conflicts if not c.resolved and item.field in c.fields}
    return frozenset(out | {item.id})


def missing_info_order_key(
    item: MissingInfo, rules: Mapping[str, BasePolicyRule]
) -> tuple[bool, int, int, str]:
    """Sort key of the missing-information ranking (ADR-027), most decisive first:

    1. items that alone would clear every finding blocker;
    2. then the most blockers cleared;
    3. then the strongest effect among the rules that need the item (deny > escalate >
       flag), i.e. the biggest swing if the item turns out unfavourable;
    4. then the field name, so the order is total.
    """
    worst = max(
        (EFFECT_WEIGHT[rules[r].on_fail] for r in item.required_by if r in rules), default=0
    )
    return (not item.unblocks, -len(item.would_clear), -worst, item.field)


#: Blocker codes whose subject is a node of the graph (and becomes a BLOCKED_BY edge).
_NODE_BLOCKERS = frozenset(BlockerCode) - {
    BlockerCode.LOW_CONFIDENCE,
    BlockerCode.UNRESOLVED_REFERENCE,
}


#: A verdict code written as a whole word (``ALLOW`` doesn't match inside ``ALLOW_WITH_...``).
_VERDICT_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])(" + "|".join(c.name for c in VerdictCode) + r")(?![A-Za-z0-9_])"
)


def summary_problems(
    summary: AuditSummary, trace: AuditTrace, nodes: Mapping[str, BaseModel] | None = None
) -> list[tuple[SummaryFallback, str]]:
    """What is wrong with ``summary`` as an account of ``trace`` (principle 9), coded.

    Shared by the trace's own check and by the LLM summarizer, which rejects an answer
    with any problem here (recording the first code) before it can reach a trace.
    """
    nodes = trace.nodes() if nodes is None else nodes
    out = [
        (SummaryFallback.UNKNOWN_CITATION, f"summary cites {x}, which is not a node of this trace")
        for x in summary.cited_ids
        if x not in nodes
    ]
    missing = sorted(trace.required_summary_citations() - set(summary.cited_ids))
    if missing:
        out.append(
            (
                SummaryFallback.MISSING_REQUIRED_CITATION,
                f"summary must cite the verdict and every blocker subject; missing {missing}",
            )
        )
    named = set(_VERDICT_TOKEN_RE.findall(summary.text))
    if named != {trace.verdict.code.name}:
        out.append(
            (
                SummaryFallback.WRONG_VERDICT,
                f"summary must name the verdict {trace.verdict.code.name} and no other code; "
                f"names {sorted(named)}",
            )
        )
    return out


class AuditTrace(Contract):
    schema_version: Literal["1.0"] = Field(
        description=f"Contract version (currently {SCHEMA_VERSION}); required in stored traces."
    )
    trace_id: TraceId
    proposal_hash: ContentHash = Field(description="DecisionProposal.content_hash() of `proposal`.")
    input_fingerprint: ContentHash = Field(description="Proposal hash + resolved source hashes.")
    component_versions: ComponentVersions
    run: RunInfo

    proposal: DecisionProposal = Field(description="Exactly as submitted by the agent.")
    unresolved_refs: tuple[GraphNodeId, ...] = Field(
        default=(),
        description="IDs the agent referenced that the auditor could not resolve in this case.",
    )

    sources: tuple[Source, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    observations: tuple[Claim, ...] = Field(
        default=(), description="Claims the auditor read from evidence itself ('obs_' ids)."
    )
    verifications: tuple[ClaimVerification, ...] = ()
    omissions: tuple[Omission, ...] = Field(
        default=(), description="Material facts in the case file the agent did not claim."
    )
    policy_rules: tuple[PolicyRule, ...] = Field(
        default=(), description="Snapshot of the rules exactly as evaluated."
    )
    policy_results: tuple[PolicyResult, ...] = ()
    conflicts: tuple[Conflict, ...] = ()
    missing_info: tuple[MissingInfo, ...] = ()
    review_findings: tuple[ReviewFinding, ...] = Field(
        default=(), description="Advisory concerns of the independent reviewer (ADR-055)."
    )
    prediction: Prediction | None = None
    self_consistency: SelfConsistency | None = Field(
        default=None, description="Re-runs of the agent submitted with the proposal, if any."
    )
    steps: tuple[AuditStep, ...] = Field(min_length=1)
    verdict: Verdict
    summary: AuditSummary | None = Field(
        default=None,
        description=(
            "Plain-language account of the audit; it explains, never decides. Every audit "
            "the engine returns has one (AuditedDecision requires it)."
        ),
    )

    # ------------------------------------------------------------------ graph views

    @property
    def case_id(self) -> str:
        return self.proposal.task.case_id

    def _iter_nodes(self) -> Iterator[tuple[str, BaseModel]]:
        p = self.proposal
        yield p.id, p
        yield from ((c.id, c) for c in p.claims)
        yield from ((t.id, t) for t in p.tool_calls)
        for group in (
            self.sources,
            self.evidence,
            self.observations,
            self.verifications,
            self.omissions,
            self.policy_rules,
            self.policy_results,
            self.conflicts,
            self.missing_info,
            self.review_findings,
            self.steps,
        ):
            yield from ((n.id, n) for n in group)
        if self.prediction is not None:
            yield self.prediction.id, self.prediction
        yield self.verdict.id, self.verdict

    def nodes(self) -> dict[str, BaseModel]:
        """All evidence-graph nodes keyed by ID (first wins if duplicated)."""
        out: dict[str, BaseModel] = {}
        for nid, node in self._iter_nodes():
            out.setdefault(nid, node)
        return out

    def references(self) -> tuple[Edge, ...]:
        """Every node -> node reference: the single definition of the graph's edges."""
        r = EdgeRelation
        p = self.proposal
        edges = [Edge(p.id, c.id, r.ASSERTS) for c in p.claims]
        edges += [Edge(p.id, e, r.REFERENCES) for e in p.evidence_refs]
        edges += [Edge(p.id, t.id, r.CALLED) for t in p.tool_calls]
        edges += [Edge(p.id, x, r.CITES) for x in p.rationale.cited_ids]
        for t in p.tool_calls:
            edges += [Edge(t.id, s, r.PRODUCED) for s in t.result_source_ids]
        edges += [Edge(e.id, e.provenance.source_id, r.EXCERPT_OF) for e in self.evidence]
        for c in (*p.claims, *self.observations):
            edges += [Edge(c.id, e, r.SUPPORTED_BY) for e in c.evidence_ids]
            edges += [Edge(c.id, d, r.DERIVED_FROM) for d in c.derived_from]
        for v in self.verifications:
            edges.append(Edge(v.id, v.claim_id, r.VERIFIES))
            edges += [Edge(v.id, o, r.COMPARED_WITH) for o in v.observation_ids]
            edges += [Edge(v.id, e, r.CHECKED) for e in v.checked_evidence_ids]
        for om in self.omissions:
            edges += [Edge(om.id, o, r.BASED_ON) for o in om.observation_ids]
        for pr in self.policy_results:
            edges.append(Edge(pr.id, pr.rule_id, r.EVALUATES))
            edges += [Edge(pr.id, c, r.USES) for c in pr.claim_ids]
            edges += [Edge(pr.id, e, r.RESTS_ON) for e in pr.evidence_ids]
            edges += [Edge(pr.id, x, r.JUDGED) for x in pr.subject_ids]
        for cf in self.conflicts:
            edges += [Edge(cf.id, c, r.INVOLVES) for c in cf.claim_ids]
            if cf.resolution:
                edges.append(Edge(cf.id, cf.resolution.chosen_claim_id, r.RESOLVED_TO))
        for m in self.missing_info:
            edges += [Edge(m.id, rule, r.REQUIRED_BY) for rule in m.required_by]
            edges += [Edge(m.id, x, r.WOULD_CLEAR) for x in m.would_clear]
        for rv in self.review_findings:
            edges += [Edge(rv.id, x, r.CONCERNS) for x in rv.cited_ids]
        if self.prediction is not None:
            pred = self.prediction
            edges += [Edge(pred.id, c, r.USES) for c in pred.input_claim_ids]
        for s in self.steps:
            edges += [Edge(s.id, x, r.STEP_INPUT) for x in s.inputs]
            edges += [Edge(s.id, x, r.STEP_OUTPUT) for x in s.outputs]
        vd = self.verdict
        edges.append(Edge(vd.id, vd.proposal_id, r.JUDGES))
        edges += [
            Edge(vd.id, b.subject, r.BLOCKED_BY)
            for b in vd.blockers
            if b.code in _NODE_BLOCKERS and b.subject is not None
        ]
        edges += [Edge(vd.id, w.subject, r.WARNED_BY) for w in vd.warnings]
        edges += [Edge(vd.id, x, r.CITES) for x in vd.rationale.cited_ids]
        for comp in vd.confidence.components:
            edges += [Edge(vd.id, x, r.WEIGHED) for x in comp.refs]
        return tuple(edges)

    # ------------------------------------------------------------------ audit helpers

    def verification_of(self, claim_id: str) -> ClaimVerification | None:
        return next((v for v in self.verifications if v.claim_id == claim_id), None)

    def usable_claim_ids(self) -> set[str]:
        """Claims the auditor may act on: its own observations + SUPPORTED agent claims."""
        supported = {
            v.claim_id for v in self.verifications if v.status is VerificationStatus.SUPPORTED
        }
        return {o.id for o in self.observations} | supported

    def compute_blockers(self) -> tuple[Blocker, ...]:
        """Reasons the proposal cannot be approved, derived from the graph alone."""
        return compute_blockers(
            proposed_decision=self.proposal.proposed_decision,
            policy_results=self.policy_results,
            conflicts=self.conflicts,
            missing_info=self.missing_info,
            verifications=self.verifications,
            omissions=self.omissions,
            unresolved_refs=self.unresolved_refs,
            confidence=self.verdict.confidence,
            review_findings=self.review_findings,
        )

    def compute_warnings(self) -> tuple[VerdictWarning, ...]:
        """Findings an allowed action must carry, derived from the graph alone."""
        return compute_warnings(
            proposed_decision=self.proposal.proposed_decision,
            policy_results=self.policy_results,
            conflicts=self.conflicts,
            missing_info=self.missing_info,
            verifications=self.verifications,
            review_findings=self.review_findings,
        )

    def required_summary_citations(self) -> frozenset[str]:
        """Nodes every summary must cite: the verdict and each blocker subject node."""
        vd = self.verdict
        subjects = {b.subject for b in vd.blockers if b.code in _NODE_BLOCKERS and b.subject}
        return frozenset({vd.id, *subjects})

    def replay_view(self) -> dict:
        """The trace minus run metadata: two replays of one case must compare equal here."""
        return self.model_dump(mode="json", exclude={"run"})

    # ------------------------------------------------------------------ validation

    @model_validator(mode="after")
    def _validate_trace(self) -> AuditTrace:
        errors = self._integrity_errors()
        if errors:
            raise ValueError("trace integrity errors:\n  - " + "\n  - ".join(errors))
        return self

    def _integrity_errors(self) -> list[str]:
        errors: list[str] = []
        seen: set[str] = set()
        for nid, _ in self._iter_nodes():
            if nid in seen:
                errors.append(f"duplicate id {nid}")
            seen.add(nid)
        nodes = self.nodes()

        expected_hash = self.proposal.content_hash()
        if self.proposal_hash != expected_hash:
            errors.append(f"proposal_hash mismatch (expected {expected_hash})")
        samples = self.self_consistency.hashes if self.self_consistency else ()
        expected_fp = compute_input_fingerprint(self.proposal_hash, self.sources, samples)
        if self.input_fingerprint != expected_fp:
            errors.append(f"input_fingerprint mismatch (expected {expected_fp})")
        errors += [
            f"source {s.id} belongs to case {s.case_id}, not {self.case_id}"
            for s in self.sources
            if s.case_id is not None and s.case_id != self.case_id
        ]

        errors += self._reference_errors(nodes)
        errors += [
            f"observation {o.id}: observations must use the 'obs_' prefix"
            for o in self.observations
            if o.author is not IdPrefix.OBSERVATION
        ]
        errors += [
            f"observation {c} is part of a derivation cycle"
            for c in derivation_cycles(self.observations)
        ]
        errors += self._verification_errors(nodes)
        errors += self._omission_errors()
        errors += self._usage_errors(nodes)
        errors += self._policy_errors(nodes)
        errors += self._missing_errors()
        errors += self._step_errors(nodes)
        errors += self._verdict_errors()
        errors += self._confidence_errors()
        errors += self._summary_errors(nodes)
        return errors

    def _reference_errors(self, nodes: dict[str, BaseModel]) -> list[str]:
        errors: list[str] = []
        dangling_agent_refs: set[str] = set()
        for edge in self.references():
            if edge.target in nodes:
                continue
            if kind_of(edge.source) in AGENT_PREFIXES:
                dangling_agent_refs.add(edge.target)
            else:
                errors.append(f"{edge.source} --{edge.relation}--> {edge.target}: unknown id")
        listed = set(self.unresolved_refs)
        if len(listed) != len(self.unresolved_refs):
            errors.append("unresolved_refs lists an id twice")
        errors += [
            f"agent reference {ref} does not resolve and is not in unresolved_refs"
            for ref in sorted(dangling_agent_refs - listed)
        ]
        errors += [
            f"unresolved_refs lists {ref}, but nothing the agent cites is unresolved there"
            for ref in sorted(listed - dangling_agent_refs)
        ]
        for comp in self.verdict.confidence.components:
            if len(set(comp.refs)) != len(comp.refs):
                errors.append(f"confidence component '{comp.name}' lists a ref twice")
        return errors

    def _verification_errors(self, nodes: dict[str, BaseModel]) -> list[str]:
        errors: list[str] = []
        per_claim: dict[str, int] = {}
        claims = {c.id: c for c in self.proposal.claims}
        observations = {o.id: o for o in self.observations}
        for v in self.verifications:
            per_claim[v.claim_id] = per_claim.get(v.claim_id, 0) + 1
            claim = claims.get(v.claim_id)
            if claim is None:
                continue  # reported as a dangling reference
            resolvable = {e for e in claim.evidence_ids if e in nodes}
            if set(v.checked_evidence_ids) != resolvable:
                errors.append(
                    f"{v.id}: must check exactly the claim's resolvable citations "
                    f"{sorted(resolvable)}, checked {sorted(v.checked_evidence_ids)}"
                )
            ungrounded = not claim.is_derived and not resolvable
            if ungrounded != (v.reason is UnsupportedReason.NO_RESOLVABLE_CITATION):
                errors.append(
                    f"{v.id}: reason {v.reason} but claim {claim.id} "
                    f"{'has no' if ungrounded else 'has'} resolvable grounding"
                )
            for q in v.citations:
                ev = nodes.get(q.evidence_id)
                if isinstance(ev, Evidence) and ev.content[q.start : q.end] != q.quote:
                    errors.append(
                        f"{v.id}: quote {q.quote!r} is not {q.evidence_id}"
                        f"[{q.start}:{q.end}] (fabricated span)"
                    )
            for oid in v.observation_ids:
                obs = observations.get(oid)
                if obs is None:
                    continue  # reported as a dangling reference
                if obs.field != claim.field:
                    errors.append(f"{v.id}: compares {claim.field} with {oid} about {obs.field}")
                if obs.evidence_ids and not set(obs.evidence_ids) & resolvable:
                    errors.append(f"{v.id}: {oid} is not read from evidence the claim cites")
        for cid in claims:
            n = per_claim.get(cid, 0)
            if n != 1:
                errors.append(f"agent claim {cid} has {n} verifications; it needs exactly 1")
        return errors

    def _omission_errors(self) -> list[str]:
        errors: list[str] = []
        claimed = {c.field for c in self.proposal.claims}
        observations = {o.id: o for o in self.observations}
        fields = [om.field for om in self.omissions]
        errors += [
            f"field {f} has more than one omission"
            for f in sorted({f for f in fields if fields.count(f) > 1})
        ]
        for om in self.omissions:
            if om.field in claimed:
                errors.append(f"{om.id}: the agent does claim {om.field}; it was not omitted")
            for oid in om.observation_ids:
                obs = observations.get(oid)
                if obs is not None and obs.field != om.field:
                    errors.append(f"{om.id}: {oid} is about {obs.field}, not {om.field}")
        return errors

    def _usage_errors(self, nodes: dict[str, BaseModel]) -> list[str]:
        usable = self.usable_claim_ids()
        uses: list[tuple[str, str]] = [
            (pr.id, c) for pr in self.policy_results for c in pr.claim_ids
        ]
        if self.prediction is not None:
            uses += [(self.prediction.id, c) for c in self.prediction.input_claim_ids]
        uses += [(cf.id, c) for cf in self.conflicts for c in cf.claim_ids]
        errors = [
            f"{user} relies on {cid}, which is neither an observation nor a SUPPORTED agent claim"
            for user, cid in uses
            if cid in nodes and cid not in usable
        ]
        for cf in self.conflicts:
            for cid in cf.claim_ids:
                claim = nodes.get(cid)
                if isinstance(claim, Claim) and claim.field not in cf.fields:
                    errors.append(f"{cf.id}: claim {cid} is about {claim.field}, not {cf.fields}")
        return errors

    def _policy_errors(self, nodes: dict[str, BaseModel]) -> list[str]:
        errors: list[str] = []
        rules = {r.id: r for r in self.policy_rules}
        if len(rules) != len(self.policy_rules):
            errors.append("the policy snapshot lists a rule id twice")
        claims = {c.id: c for c in (*self.proposal.claims, *self.observations)}
        verifications = {v.claim_id: v for v in self.verifications}
        per_rule: dict[str, int] = {}
        for pr in self.policy_results:
            per_rule[pr.rule_id] = per_rule.get(pr.rule_id, 0) + 1
            rule = rules.get(pr.rule_id)
            if rule is None:
                continue  # reported as a dangling reference
            if pr.rule_version != rule.version:
                errors.append(f"{pr.id}: rule_version {pr.rule_version} != snapshot {rule.version}")
            expected = {
                PolicyStatus.PASS: None,
                PolicyStatus.FAIL: rule.on_fail,
                PolicyStatus.NOT_EVALUABLE: rule.on_missing,
            }[pr.status]
            if pr.effect != expected:
                errors.append(
                    f"{pr.id}: effect {pr.effect} but rule {rule.id} prescribes {expected}"
                )
            rests_on = sorted(
                {e for c in pr.claim_ids for e in claim_evidence(c, claims, verifications)}
            )
            if list(pr.evidence_ids) != rests_on:
                errors.append(
                    f"{pr.id}: evidence_ids must be the evidence its claims rest on, "
                    f"sorted: {rests_on}"
                )
            if RuleKind(rule.kind) in FIELD_RULE_KINDS:
                errors += self._field_rule_errors(pr, rule, claims)
            elif isinstance(rule, ForbiddenRule):
                errors += self._forbidden_errors(pr, rule)
            elif isinstance(rule, ActionRule):
                errors += self._subject_errors(pr, rule, action_findings(rule, self.proposal), ())
            else:
                assert isinstance(rule, ClaimIntegrityRule)
                found = integrity_findings(rule, self.verifications)
                errors += self._subject_errors(pr, rule, found, found)
        errors += [
            f"rule {rid} has {per_rule.get(rid, 0)} results; every snapshotted rule needs exactly 1"
            for rid in rules
            if per_rule.get(rid, 0) != 1
        ]
        return errors

    def _field_rule_errors(
        self, pr: PolicyResult, rule: BasePolicyRule, claims: dict[str, Claim]
    ) -> list[str]:
        errors: list[str] = []
        (field,) = rule.reads
        errors += [
            f"{pr.id}: uses {c} about {claims[c].field}, not rule field {field}"
            for c in pr.claim_ids
            if c in claims and claims[c].field != field
        ]
        if pr.subject_ids:
            errors.append(f"{pr.id}: a {rule.kind} rule judges claims, not {list(pr.subject_ids)}")
        if isinstance(rule, RequiredEvidenceRule):
            if pr.status is PolicyStatus.NOT_EVALUABLE:
                errors.append(f"{pr.id}: a required-evidence rule always passes or fails")
            elif (pr.status is PolicyStatus.PASS) != bool(pr.claim_ids):
                errors.append(
                    f"{pr.id}: a required-evidence rule passes exactly when it cites claims"
                )
        elif pr.status is not PolicyStatus.NOT_EVALUABLE and not pr.claim_ids:
            errors.append(f"{pr.id}: an evaluated rule must cite the claims it was evaluated on")
        return errors

    def _forbidden_errors(self, pr: PolicyResult, rule: ForbiddenRule) -> list[str]:
        errors: list[str] = []
        found = forbidden_findings(rule, self.proposal, self.sources)
        expected_status = PolicyStatus.FAIL if found else PolicyStatus.PASS
        if pr.status is not expected_status:
            errors.append(f"{pr.id}: forbidden rule {rule.id} must be {expected_status}")
        subjects = tuple(dict.fromkeys((self.proposal.id, *found)))
        if pr.subject_ids != subjects:
            errors.append(f"{pr.id}: must judge exactly {list(subjects)}")
        if pr.claim_ids:
            errors.append(f"{pr.id}: a forbidden rule judges actions, not claims")
        return errors

    def _subject_errors(
        self,
        pr: PolicyResult,
        rule: BasePolicyRule,
        found: tuple[str, ...],
        judged: tuple[str, ...],
    ) -> list[str]:
        """An action or claim-integrity result, recomputed: FAIL exactly when something
        was found; it judges the proposal (and, for claim integrity, the verifications it
        found) and uses no claims."""
        errors: list[str] = []
        expected_status = PolicyStatus.FAIL if found else PolicyStatus.PASS
        if pr.status is not expected_status:
            errors.append(f"{pr.id}: {rule.kind} rule {rule.id} must be {expected_status}")
        subjects = tuple(dict.fromkeys((self.proposal.id, *judged)))
        if pr.subject_ids != subjects:
            errors.append(f"{pr.id}: must judge exactly {list(subjects)}")
        if pr.claim_ids or pr.evidence_ids:
            errors.append(f"{pr.id}: a {rule.kind} rule judges subjects, not claims")
        return errors

    def _missing_errors(self) -> list[str]:
        errors: list[str] = []
        items = self.missing_info
        fields = [m.field for m in items]
        errors += [
            f"field {f} is listed as missing more than once"
            for f in sorted({f for f in fields if fields.count(f) > 1})
        ]
        if [m.rank for m in items] != list(range(1, len(items) + 1)):
            errors.append("missing info must be listed by rank 1..n")
        blocking = {
            b.subject
            for b in self.verdict.blockers
            if b.code is not BlockerCode.LOW_CONFIDENCE and b.subject is not None
        }
        for m in items:
            clear = sorted(blocking & clearable_by(m, self.policy_results, self.conflicts))
            if list(m.would_clear) != clear:
                errors.append(f"{m.id}: would clear {clear}, not {list(m.would_clear)}")
            unblocks = bool(blocking) and blocking <= set(clear)
            if m.unblocks != unblocks:
                errors.append(f"{m.id}: unblocks must be {unblocks}")
        rules = {r.id: r for r in self.policy_rules}
        keys = [missing_info_order_key(m, rules) for m in items]
        if keys != sorted(keys):
            errors.append("missing info is not in ranking order (see missing_info_order_key)")
        return errors

    def _step_errors(self, nodes: dict[str, BaseModel]) -> list[str]:
        errors: list[str] = []
        order = {s.id: s.order for s in self.steps}
        if len(set(order.values())) != len(self.steps):
            errors.append("audit step orders must be unique")
        produced: dict[str, int] = {}
        for s in self.steps:
            for ref in (*s.inputs, *s.outputs):
                if ref in order and order[ref] >= s.order:
                    errors.append(f"{s.id} references {ref}, which is not an earlier step")
            for out in s.outputs:
                kind = kind_of(out)
                if kind not in AUDITOR_PREFIXES | STORE_PREFIXES or kind is IdPrefix.STEP:
                    errors.append(f"{s.id} outputs {out}; steps produce findings, not '{kind}'")
                produced[out] = produced.get(out, 0) + 1
        for nid in nodes:
            kind = kind_of(nid)
            if kind in AUDITOR_PREFIXES and kind is not IdPrefix.STEP and produced.get(nid) != 1:
                errors.append(
                    f"{nid} must be output by exactly one step, got {produced.get(nid, 0)}"
                )
        decide = [s for s in self.steps if s.kind is StepKind.DECIDE]
        if len(decide) != 1:
            errors.append(f"expected exactly 1 decide step, found {len(decide)}")
        else:
            if decide[0].order != max(order.values()):
                errors.append("the decide step must be the last step")
            if self.verdict.id not in decide[0].outputs:
                errors.append("the decide step must output the verdict")
        return errors

    def _verdict_errors(self) -> list[str]:
        errors: list[str] = []
        vd, p = self.verdict, self.proposal
        if vd.proposal_id != p.id:
            errors.append(f"verdict judges {vd.proposal_id}, but the trace holds {p.id}")
        if vd.proposed_decision is not p.proposed_decision:
            errors.append("verdict.proposed_decision does not match the proposal")
        expected = {b.key for b in self.compute_blockers()}
        actual = {b.key for b in vd.blockers}
        errors += [f"verdict misses blocker {k}" for k in sorted(expected - actual, key=str)]
        errors += [
            f"verdict lists unfounded blocker {k}" for k in sorted(actual - expected, key=str)
        ]
        want = {w.key for w in self.compute_warnings()}
        got = {w.key for w in vd.warnings}
        errors += [f"verdict misses warning {k}" for k in sorted(want - got)]
        errors += [f"verdict lists unfounded warning {k}" for k in sorted(got - want)]
        return errors

    def _summary_errors(self, nodes: dict[str, BaseModel]) -> list[str]:
        if self.summary is None:
            return []
        return [msg for _, msg in summary_problems(self.summary, self, nodes)]

    def _confidence_errors(self) -> list[str]:
        conf = self.verdict.confidence
        if conf.method != CONFIDENCE_METHOD:
            return [
                f"confidence method {conf.method!r} is unknown; only {CONFIDENCE_METHOD} "
                "can be recomputed from a trace"
            ]
        errors: list[str] = []
        if conf.is_probability:
            errors.append(f"{CONFIDENCE_METHOD} is uncalibrated; it cannot claim calibration")
        types = {s.source_type for s in self.sources}
        if set(conf.source_reliability) != types:
            return [
                *errors,
                "confidence.source_reliability must give exactly the case's source types "
                f"{sorted(types)}, got {sorted(conf.source_reliability)}",
            ]
        expected = score_confidence(
            proposal=self.proposal,
            observations=self.observations,
            verifications=self.verifications,
            evidence=self.evidence,
            sources=self.sources,
            conflicts=self.conflicts,
            policy_rules=self.policy_rules,
            policy_results=self.policy_results,
            missing_info=self.missing_info,
            self_consistency=self.self_consistency,
            reliability=conf.source_reliability,
            weights={c.name: c.weight for c in conf.components},
            escalation_threshold=conf.escalation_threshold,
        )
        got = {c.name: c for c in conf.components}
        want = {c.name: c for c in expected.components}
        if list(got) != list(want):
            errors.append(f"confidence components must be {list(want)}, got {list(got)}")
        for name in want.keys() & got.keys():
            g, w = got[name], want[name]
            if abs(g.value - w.value) > TOLERANCE:
                errors.append(f"confidence component {name}: value {g.value}, recomputed {w.value}")
            if g.refs != w.refs:
                errors.append(
                    f"confidence component {name}: refs {list(g.refs)}, recomputed {list(w.refs)}"
                )
        if abs(conf.overall - expected.overall) > TOLERANCE:
            errors.append(f"confidence overall {conf.overall}, recomputed {expected.overall}")
        return errors
