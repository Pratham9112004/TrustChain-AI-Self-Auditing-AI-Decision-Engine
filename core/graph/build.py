"""build_graph: an AuditTrace (plus any outcomes) as a NetworkX MultiDiGraph (ADR-017).

The graph is a *projection* of the trace, never a second source of truth:

1. every node of the trace becomes a graph node; IDs the agent cited that did not
   resolve become placeholder nodes (``resolved=False``), so the gap stays visible;
2. every edge of ``AuditTrace.references()`` (the single definition of the graph's
   edges, ADR-004) becomes a graph edge, with its coarse ``edge_type``;
3. the builder then *interprets* auditor findings into edges the brief asks for, each
   carrying ``via`` = the finding it comes from:

   - ``supports``: the evidence a SUPPORTED verification rests on -> the agent claim; the
     evidence an observation was read from -> that observation;
   - ``contradicts``: the evidence a CONTRADICTED verification rests on -> the agent claim;
     for a conflict, the evidence behind each claim -> every other claim in the conflict
     that disagrees with it (``resolved`` records whether the conflict was settled);
   - ``constrained_by``: each claim a policy result used, and the verdict -> the rule.

"Rests on" means the evidence behind the decisive finding, not everything the verifier
checked: the evidence its quotes come from, or the evidence the auditor's observations were
read from (through derived observations to the readings they were computed from). A claim
citing one agreeing and one disagreeing excerpt is CONTRADICTED, and only the disagreeing
excerpt gets the ``contradicts`` edge.

Agent citations never become ``supports`` (principle 1): an UNSUPPORTED claim gets no
stance edge, whatever it cites.

Outcomes live outside the trace (ADR-009); they are attached as ``out --outcome_of--> vd``
after ``validate_feedback()`` accepts them.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import networkx as nx
from pydantic import BaseModel

from core.contracts import (
    AuditTrace,
    BasePolicyRule,
    Claim,
    ClaimVerification,
    Conflict,
    ConflictKind,
    DecisionProposal,
    Evidence,
    MissingInfo,
    Outcome,
    PolicyResult,
    Prediction,
    Source,
    ToolCall,
    Verdict,
    VerificationStatus,
    kind_of,
    validate_feedback,
)
from core.contracts.trace import AuditStep
from core.graph.model import (
    GRAPH_BUILDER_VERSION,
    NODE_TYPES,
    OWNERS,
    BuilderRelation,
    edge_key,
    edge_type_of,
)

_MAX_LABEL = 72


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _MAX_LABEL else text[: _MAX_LABEL - 3] + "..."


def label_of(node: BaseModel) -> str:
    """One-line, human-readable description of a node (for printing, not for logic)."""
    match node:
        case Claim():
            unit = f" {node.unit}" if node.unit else ""
            return _short(f"{node.field} = {node.value!r}{unit}")
        case Evidence():
            return _short(repr(node.content))
        case Source():
            issuer = f" from {node.issuer}" if node.issuer else ""
            return _short(f"{node.source_type}{issuer}")
        case DecisionProposal():
            return _short(f"{node.agent_id} proposes {node.proposed_decision.value}")
        case ToolCall():
            return _short(f"{node.tool} ({node.status.value})")
        case ClaimVerification():
            return f"{node.claim_id} {node.status.value}"
        case Conflict():
            state = "resolved" if node.resolved else "UNRESOLVED"
            return _short(f"{node.kind.value} on {', '.join(node.fields)} ({state})")
        case MissingInfo():
            return _short(f"#{node.rank} {node.field} {node.reason.value} ({node.impact.value})")
        case BasePolicyRule():
            return _short(node.description)
        case PolicyResult():
            effect = f" -> {node.effect.value}" if node.effect else ""
            return f"{node.rule_id} {node.status.value}{effect}"
        case Prediction():
            return _short(f"predicts {node.target}")
        case AuditStep():
            return f"{node.order}. {node.kind.value}"
        case Verdict():
            return f"{node.decision.value} (agent proposed {node.proposed_decision.value})"
        case Outcome():
            return _short(f"{node.target} = {node.actual!r}")
    return type(node).__name__  # pragma: no cover - every graph node type is listed above


def _add_node(g: nx.MultiDiGraph, node_id: str, node: BaseModel | None) -> None:
    kind = kind_of(node_id)
    g.add_node(
        node_id,
        kind=kind.value,
        node_type=NODE_TYPES[kind].value,
        owner=OWNERS[kind].value,
        resolved=node is not None,
        label=label_of(node) if node is not None else "(not found in this case)",
        data=node.model_dump(mode="json") if node is not None else None,
    )


def _add_edge(
    g: nx.MultiDiGraph, src: str, dst: str, relation: str, via: str | None = None, **attrs: Any
) -> None:
    g.add_edge(
        src,
        dst,
        key=edge_key(relation, via),
        relation=relation,
        edge_type=edge_type_of(relation, kind_of(src)).value,
        via=via,
        **attrs,
    )


def _evidence_basis(
    claim_id: str, claims: dict[str, Claim], resolved: set[str], seen: frozenset[str] = frozenset()
) -> list[str]:
    """Resolved evidence a claim rests on, following derivations (document order, no dups)."""
    claim = claims.get(claim_id)
    if claim is None or claim_id in seen:
        return []
    out = [e for e in claim.evidence_ids if e in resolved]
    for parent in claim.derived_from:
        out += _evidence_basis(parent, claims, resolved, seen | {claim_id})
    return list(dict.fromkeys(out))


def _observed_evidence(obs_id: str, claims: dict[str, Claim]) -> list[str]:
    """Evidence an observation was read from; for a derived one, that of its inputs."""
    obs = claims[obs_id]
    out = list(obs.evidence_ids)
    for parent in obs.derived_from:
        out += _observed_evidence(parent, claims)
    return out


def _decisive_evidence(v: ClaimVerification, claims: dict[str, Claim]) -> list[str]:
    """The evidence a decisive verification rests on (document order, no dups)."""
    out = [q.evidence_id for q in v.citations]
    for o in v.observation_ids:
        out += _observed_evidence(o, claims)
    return list(dict.fromkeys(out))


def _disagree(conflict: Conflict, a: Claim, b: Claim) -> bool:
    # A weighed value mismatch says which claims agree: those on the same side. Without
    # sides, claims with the same value agree. Across fields, every claim in the
    # conflict is inconsistent with the others.
    if conflict.sides:
        return conflict.side_of(a.id) is not conflict.side_of(b.id)
    if conflict.kind is ConflictKind.VALUE_MISMATCH:
        return a.value != b.value
    return True


def _interpret(g: nx.MultiDiGraph, trace: AuditTrace) -> None:
    claims = {c.id: c for c in (*trace.proposal.claims, *trace.observations)}
    resolved = {e.id for e in trace.evidence}

    for obs in trace.observations:
        for ev in obs.evidence_ids:
            _add_edge(g, ev, obs.id, BuilderRelation.SUPPORTS, via=obs.id)

    stance = {
        VerificationStatus.SUPPORTED: BuilderRelation.SUPPORTS,
        VerificationStatus.CONTRADICTED: BuilderRelation.CONTRADICTS,
    }
    for v in trace.verifications:
        relation = stance.get(v.status)
        if relation is not None:
            for ev in _decisive_evidence(v, claims):
                _add_edge(g, ev, v.claim_id, relation, via=v.id)

    for cf in trace.conflicts:
        members = [claims[c] for c in cf.claim_ids if c in claims]
        for target in members:
            own = set(_evidence_basis(target.id, claims, resolved))
            for other in members:
                if other.id == target.id or not _disagree(cf, target, other):
                    continue
                for ev in _evidence_basis(other.id, claims, resolved):
                    if ev not in own and not g.has_edge(
                        ev, target.id, edge_key(BuilderRelation.CONTRADICTS, cf.id)
                    ):
                        _add_edge(
                            g,
                            ev,
                            target.id,
                            BuilderRelation.CONTRADICTS,
                            via=cf.id,
                            resolved=cf.resolved,
                        )

    for pr in trace.policy_results:
        for cid in pr.claim_ids:
            _add_edge(g, cid, pr.rule_id, BuilderRelation.CONSTRAINED_BY, via=pr.id)
        _add_edge(g, trace.verdict.id, pr.rule_id, BuilderRelation.CONSTRAINED_BY, via=pr.id)


def attach_outcome(g: nx.MultiDiGraph, trace: AuditTrace, outcome: Outcome) -> None:
    """Add an outcome node linked to the verdict. Raises ValueError if it doesn't fit."""
    validate_feedback(trace, outcome)
    if outcome.id in g and g.nodes[outcome.id]["data"] != outcome.model_dump(mode="json"):
        raise ValueError(f"outcome {outcome.id} is already in the graph with different content")
    _add_node(g, outcome.id, outcome)
    _add_edge(g, outcome.id, trace.verdict.id, BuilderRelation.OUTCOME_OF)


def build_graph(trace: AuditTrace, outcomes: Iterable[Outcome] = ()) -> nx.MultiDiGraph:
    """The evidence graph of one audit. Same trace -> identical graph."""
    g = nx.MultiDiGraph(
        trace_id=trace.trace_id,
        case_id=trace.case_id,
        proposal_id=trace.proposal.id,
        builder=GRAPH_BUILDER_VERSION,
    )
    nodes = trace.nodes()
    for node_id, node in nodes.items():
        _add_node(g, node_id, node)
    for edge in trace.references():
        if edge.target not in g:
            _add_node(g, edge.target, None)  # an agent reference that did not resolve
        _add_edge(g, edge.source, edge.target, edge.relation.value)
    _interpret(g, trace)
    for outcome in outcomes:
        attach_outcome(g, trace, outcome)
    return g
