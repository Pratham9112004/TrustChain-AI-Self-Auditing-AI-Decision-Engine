"""The evidence graph: an audit trace as a NetworkX graph, its queries, and its persistence."""

from __future__ import annotations

from core.graph.build import attach_outcome, build_graph, label_of
from core.graph.model import (
    GRAPH_BUILDER_VERSION,
    NODE_TYPES,
    OWNERS,
    BuilderRelation,
    EdgeType,
    NodeType,
    Owner,
    edge_key,
    edge_type_of,
)
from core.graph.persist import GraphRepository, GraphStoreError
from core.graph.queries import (
    ClaimLineage,
    EvidenceLineage,
    EvidenceLink,
    ForAgainst,
    RawCheck,
    RawStatus,
    SourceLineage,
    check_raw,
    claim_ids,
    evidence_for_against,
    lineage,
)
from core.graph.render import (
    render_for_against,
    render_graph,
    render_lineage,
    to_node_link,
    to_node_link_json,
)

__all__ = [
    "GRAPH_BUILDER_VERSION",
    "NODE_TYPES",
    "OWNERS",
    "BuilderRelation",
    "ClaimLineage",
    "EdgeType",
    "EvidenceLineage",
    "EvidenceLink",
    "ForAgainst",
    "GraphRepository",
    "GraphStoreError",
    "NodeType",
    "Owner",
    "RawCheck",
    "RawStatus",
    "SourceLineage",
    "attach_outcome",
    "build_graph",
    "check_raw",
    "claim_ids",
    "edge_key",
    "edge_type_of",
    "evidence_for_against",
    "label_of",
    "lineage",
    "render_for_against",
    "render_graph",
    "render_lineage",
    "to_node_link",
    "to_node_link_json",
]
