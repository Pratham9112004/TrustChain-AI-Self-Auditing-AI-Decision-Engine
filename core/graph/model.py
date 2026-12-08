"""The evidence graph's vocabulary, on two levels (ADR-017).

Every node keeps its fine ``kind`` (the ID prefix: ``ev``, ``clm``, ``cv``...) and gets a
coarse ``node_type`` from the brief's vocabulary (Evidence, Claim, Policy, Verdict,
Outcome) plus three structural types (Proposal, Finding, Step). Every edge keeps its fine
``relation`` (from ``AuditTrace.references()`` or added by the builder) and gets a coarse
``edge_type``:

- ``supports`` / ``contradicts``: evidence -> claim. Only auditor findings create these
  (a SUPPORTED/CONTRADICTED verification, a conflict, an observation read from evidence).
  The agent can never create one by citing something.
- ``cites``: what the agent says backs its claims. Unverified by definition.
- ``derived_from``: evidence -> source, claim -> input claim, observation -> evidence.
- ``constrained_by``: policy result / missing info / claim / verdict -> rule.
- ``structural``: everything else (steps, verdict blockers, proposal membership...).
"""

from __future__ import annotations

from enum import StrEnum

from core.contracts import EdgeRelation, IdPrefix

GRAPH_BUILDER_VERSION = "graph_builder@0.3.0"


class NodeType(StrEnum):
    EVIDENCE = "evidence"  # sources and excerpts
    CLAIM = "claim"  # agent claims and auditor observations
    POLICY = "policy"  # rules and their results
    VERDICT = "verdict"
    OUTCOME = "outcome"
    PROPOSAL = "proposal"  # the proposal and its tool calls
    FINDING = "finding"  # verifications, conflicts, missing info, predictions
    STEP = "step"


NODE_TYPES: dict[IdPrefix, NodeType] = {
    IdPrefix.SOURCE: NodeType.EVIDENCE,
    IdPrefix.EVIDENCE: NodeType.EVIDENCE,
    IdPrefix.AGENT_CLAIM: NodeType.CLAIM,
    IdPrefix.OBSERVATION: NodeType.CLAIM,
    IdPrefix.RULE: NodeType.POLICY,
    IdPrefix.POLICY_RESULT: NodeType.POLICY,
    IdPrefix.VERDICT: NodeType.VERDICT,
    IdPrefix.OUTCOME: NodeType.OUTCOME,
    IdPrefix.PROPOSAL: NodeType.PROPOSAL,
    IdPrefix.TOOL_CALL: NodeType.PROPOSAL,
    IdPrefix.VERIFICATION: NodeType.FINDING,
    IdPrefix.OMISSION: NodeType.FINDING,
    IdPrefix.CONFLICT: NodeType.FINDING,
    IdPrefix.MISSING_INFO: NodeType.FINDING,
    IdPrefix.REVIEW_FINDING: NodeType.FINDING,
    IdPrefix.PREDICTION: NodeType.FINDING,
    IdPrefix.STEP: NodeType.STEP,
}


class Owner(StrEnum):
    """Who minted the node (ADR-003): whose word it is."""

    STORE = "store"
    AGENT = "agent"
    POLICY = "policy"
    AUDITOR = "auditor"
    FEEDBACK = "feedback"  # outcomes reported after the decision


OWNERS: dict[IdPrefix, Owner] = {
    IdPrefix.SOURCE: Owner.STORE,
    IdPrefix.EVIDENCE: Owner.STORE,
    IdPrefix.PROPOSAL: Owner.AGENT,
    IdPrefix.AGENT_CLAIM: Owner.AGENT,
    IdPrefix.TOOL_CALL: Owner.AGENT,
    IdPrefix.RULE: Owner.POLICY,
    IdPrefix.OUTCOME: Owner.FEEDBACK,
    **{
        p: Owner.AUDITOR
        for p in (
            IdPrefix.OBSERVATION,
            IdPrefix.VERIFICATION,
            IdPrefix.OMISSION,
            IdPrefix.POLICY_RESULT,
            IdPrefix.CONFLICT,
            IdPrefix.MISSING_INFO,
            IdPrefix.REVIEW_FINDING,
            IdPrefix.PREDICTION,
            IdPrefix.STEP,
            IdPrefix.VERDICT,
        )
    },
}


class EdgeType(StrEnum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    DERIVED_FROM = "derived_from"
    CONSTRAINED_BY = "constrained_by"
    CITES = "cites"
    STRUCTURAL = "structural"


class BuilderRelation(StrEnum):
    """Relations the graph builder adds by interpreting auditor findings (each has a ``via``)."""

    SUPPORTS = "supports"  # evidence -> claim
    CONTRADICTS = "contradicts"  # evidence -> claim
    CONSTRAINED_BY = "constrained_by"  # claim / verdict -> rule
    OUTCOME_OF = "outcome_of"  # outcome -> verdict


_AGENT_CITATIONS = frozenset(
    {EdgeRelation.SUPPORTED_BY, EdgeRelation.REFERENCES, EdgeRelation.CITES}
)


def edge_type_of(relation: str, source_kind: IdPrefix) -> EdgeType:
    """Coarse edge type of a fine relation, given who the edge starts from."""
    if relation in (BuilderRelation.SUPPORTS, BuilderRelation.CONTRADICTS):
        return EdgeType(relation)
    if relation in (
        BuilderRelation.CONSTRAINED_BY,
        EdgeRelation.EVALUATES,
        EdgeRelation.REQUIRED_BY,
    ):
        return EdgeType.CONSTRAINED_BY
    if relation in (EdgeRelation.EXCERPT_OF, EdgeRelation.DERIVED_FROM):
        return EdgeType.DERIVED_FROM
    if relation == EdgeRelation.SUPPORTED_BY and source_kind is IdPrefix.OBSERVATION:
        return EdgeType.DERIVED_FROM  # the auditor's own reading of the evidence
    if relation in _AGENT_CITATIONS and OWNERS.get(source_kind) is Owner.AGENT:
        return EdgeType.CITES
    return EdgeType.STRUCTURAL


def edge_key(relation: str, via: str | None) -> str:
    """MultiDiGraph key: one edge per (relation, via) between two nodes."""
    return relation if via is None else f"{relation}@{via}"
