"""Queries over the evidence graph: a claim's lineage, and the evidence for/against it.

``lineage`` answers "where did this claim come from?" all the way down:

    claim -> (input claims, recursively) -> evidence -> source -> raw bytes

and, given a ``RawReader`` (either evidence store), re-reads every excerpt from the raw
source and checks it, so the chain ends in a verified fact, not a pointer.

``evidence_for_against`` answers "what speaks for and against this claim?" in three
groups. *For* and *against* come only from ``supports``/``contradicts`` edges, i.e. from
auditor findings; what the agent merely cited is reported separately as
*cited, unverified*.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import networkx as nx

from core.contracts import Evidence, IdPrefix, Source, content_hash
from core.contracts.evidence import Span
from core.evidence import RawReader, ResolvedPrior, SourceRegistry, SpanError, resolve_span
from core.graph.model import EdgeType, NodeType

_CLAIM_KINDS = (IdPrefix.AGENT_CLAIM.value, IdPrefix.OBSERVATION.value)


class RawStatus(StrEnum):
    VERIFIED = "verified"  # raw hash matches the source, and the span re-reads the excerpt
    MISMATCH = "mismatch"  # the span reads something else than the excerpt
    SOURCE_HASH_MISMATCH = "source_hash_mismatch"  # raw content is not what the source hashed
    SPAN_ERROR = "span_error"  # the span does not fit the raw content
    NO_SPAN = "no_span"  # evidence was recorded without a span: cannot re-read
    RAW_NOT_IN_STORE = "raw_not_in_store"  # no raw content available for the source


@dataclass(frozen=True)
class RawCheck:
    status: RawStatus
    excerpt: str | None = None  # what the span reads in the raw content
    detail: str = ""


@dataclass(frozen=True)
class SourceLineage:
    source_id: str
    resolved: bool
    source: Source | None = None
    reliability: ResolvedPrior | None = None


@dataclass(frozen=True)
class EvidenceLineage:
    evidence_id: str
    resolved: bool  # False: the claim cites an ID that did not resolve in this case
    evidence: Evidence | None = None
    source: SourceLineage | None = None
    raw: RawCheck | None = None

    @property
    def span(self) -> Span | None:
        return self.evidence.provenance.span if self.evidence else None


@dataclass(frozen=True)
class ClaimLineage:
    claim_id: str
    author: str  # "agent" or "auditor"
    field: str
    value: Any
    unit: str | None
    verification: str | None  # status of the auditor's verification (agent claims only)
    derivation: str | None
    evidence: tuple[EvidenceLineage, ...] = ()
    inputs: tuple[ClaimLineage, ...] = field(default=())

    def leaves(self) -> Iterator[EvidenceLineage]:
        """Every evidence item this claim rests on, through its derivations."""
        yield from self.evidence
        for parent in self.inputs:
            yield from parent.leaves()


@dataclass(frozen=True)
class EvidenceLink:
    evidence_id: str
    relation: str
    via: str | None  # the auditor finding behind the edge (None for agent citations)
    resolved: bool
    content: str | None
    conflict_resolved: bool | None = None  # for contradictions that come from a conflict


@dataclass(frozen=True)
class ForAgainst:
    claim_id: str
    for_: tuple[EvidenceLink, ...]
    against: tuple[EvidenceLink, ...]
    cited_unverified: tuple[EvidenceLink, ...]


def _claim_node(g: nx.MultiDiGraph, claim_id: str) -> dict[str, Any]:
    if claim_id not in g:
        raise KeyError(f"{claim_id} is not in the graph")
    attrs = g.nodes[claim_id]
    if attrs["kind"] not in _CLAIM_KINDS:
        raise ValueError(f"{claim_id} is a {attrs['node_type']} node, not a claim")
    return attrs  # claims always resolve: they live in the proposal or the trace


def _verification_status(g: nx.MultiDiGraph, claim_id: str) -> str | None:
    for src, _, attrs in g.in_edges(claim_id, data=True):
        if attrs["relation"] == "verifies":
            return g.nodes[src]["data"]["status"]
    return None


def check_raw(evidence: Evidence, source: Source, raw: RawReader | None) -> RawCheck:
    """Re-read ``evidence`` from its source's raw content and compare."""
    content = raw.get_raw(source.id) if raw is not None else None
    if content is None:
        return RawCheck(RawStatus.RAW_NOT_IN_STORE, detail="the store holds no raw content")
    if content_hash(content.text) != source.content_hash:
        return RawCheck(
            RawStatus.SOURCE_HASH_MISMATCH, detail="raw content does not hash to the source"
        )
    span = evidence.provenance.span
    if span is None:
        return RawCheck(RawStatus.NO_SPAN, detail="evidence has no span to re-read")
    try:
        excerpt = resolve_span(content.text, content.media_type, span)
    except SpanError as exc:
        return RawCheck(RawStatus.SPAN_ERROR, detail=str(exc))
    if excerpt != evidence.content:
        return RawCheck(RawStatus.MISMATCH, excerpt, "span reads different text")
    return RawCheck(RawStatus.VERIFIED, excerpt, "raw hash and span re-read match")


def _evidence_lineage(
    g: nx.MultiDiGraph,
    evidence_id: str,
    raw: RawReader | None,
    registry: SourceRegistry | None,
) -> EvidenceLineage:
    attrs = g.nodes[evidence_id]
    if not attrs["resolved"]:
        return EvidenceLineage(evidence_id, resolved=False)
    evidence = Evidence.model_validate(attrs["data"])
    source_id = evidence.provenance.source_id
    src_attrs = g.nodes.get(source_id)
    if src_attrs is None or not src_attrs["resolved"]:  # pragma: no cover - trace forbids it
        return EvidenceLineage(evidence_id, True, evidence, SourceLineage(source_id, False))
    source = Source.model_validate(src_attrs["data"])
    reliability = registry.prior(source.source_type) if registry is not None else None
    return EvidenceLineage(
        evidence_id,
        resolved=True,
        evidence=evidence,
        source=SourceLineage(source_id, True, source, reliability),
        raw=check_raw(evidence, source, raw),
    )


def lineage(
    g: nx.MultiDiGraph,
    claim_id: str,
    *,
    raw: RawReader | None = None,
    registry: SourceRegistry | None = None,
    _seen: frozenset[str] = frozenset(),
) -> ClaimLineage:
    """Trace a claim to its raw evidence. Raises KeyError/ValueError for a non-claim."""
    attrs = _claim_node(g, claim_id)
    data = attrs["data"]
    seen = _seen | {claim_id}
    evidence = tuple(
        _evidence_lineage(g, eid, raw, registry) for eid in data.get("evidence_ids", ())
    )
    inputs = tuple(
        lineage(g, parent, raw=raw, registry=registry, _seen=seen)
        for parent in data.get("derived_from", ())
        if parent not in seen and parent in g and g.nodes[parent]["resolved"]
    )
    return ClaimLineage(
        claim_id=claim_id,
        author="agent" if attrs["kind"] == IdPrefix.AGENT_CLAIM.value else "auditor",
        field=data["field"],
        value=data["value"],
        unit=data.get("unit"),
        verification=_verification_status(g, claim_id),
        derivation=data.get("derivation"),
        evidence=evidence,
        inputs=inputs,
    )


def _link(g: nx.MultiDiGraph, evidence_id: str, attrs: dict[str, Any]) -> EvidenceLink:
    node = g.nodes[evidence_id]
    return EvidenceLink(
        evidence_id=evidence_id,
        relation=attrs["relation"],
        via=attrs["via"],
        resolved=node["resolved"],
        content=node["data"]["content"] if node["resolved"] else None,
        conflict_resolved=attrs.get("resolved"),
    )


def evidence_for_against(g: nx.MultiDiGraph, claim_id: str) -> ForAgainst:
    """Evidence for and against a claim (auditor findings only), plus unverified citations."""
    _claim_node(g, claim_id)
    for_: list[EvidenceLink] = []
    against: list[EvidenceLink] = []
    for src, _, attrs in g.in_edges(claim_id, data=True):
        if attrs["edge_type"] == EdgeType.SUPPORTS:
            for_.append(_link(g, src, attrs))
        elif attrs["edge_type"] == EdgeType.CONTRADICTS:
            against.append(_link(g, src, attrs))
    established = {link.evidence_id for link in (*for_, *against)}
    cited = [
        _link(g, dst, attrs)
        for _, dst, attrs in g.out_edges(claim_id, data=True)
        if attrs["edge_type"] == EdgeType.CITES and dst not in established
    ]
    return ForAgainst(claim_id, tuple(for_), tuple(against), tuple(cited))


def claim_ids(g: nx.MultiDiGraph) -> tuple[str, ...]:
    """Resolved claims in the graph: agent claims first, then observations, by ID."""
    found = [
        n
        for n, a in g.nodes(data=True)
        if a["node_type"] == NodeType.CLAIM and a["resolved"] and a["kind"] in _CLAIM_KINDS
    ]
    return tuple(sorted(found, key=lambda n: (g.nodes[n]["kind"] != "clm", n)))
