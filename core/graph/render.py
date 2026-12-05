"""Plain-text rendering of the evidence graph and of claim lineage (ASCII only, so it
prints on any console), plus a node-link JSON export for the future frontend."""

from __future__ import annotations

import json
from collections import Counter

import networkx as nx

from core.evidence import describe_span
from core.graph.model import EdgeType, NodeType
from core.graph.queries import ClaimLineage, EvidenceLineage, EvidenceLink, ForAgainst


def _sort_key(g: nx.MultiDiGraph, node_id: str) -> tuple:
    """Group by kind; steps in execution order, everything else by ID."""
    a = g.nodes[node_id]
    order = (a["data"] or {}).get("order", 0) if a["kind"] == "step" else 0
    return (a["kind"], order, node_id)


def _node_line(g: nx.MultiDiGraph, node_id: str) -> str:
    a = g.nodes[node_id]
    flag = "" if a["resolved"] else "  [UNRESOLVED]"
    return f"    {node_id:<28} {a['kind']:<5} {a['owner']:<8} {a['label']}{flag}"


def render_graph(g: nx.MultiDiGraph, *, structural: bool = True) -> str:
    """Nodes grouped by node type, then edges grouped by edge type.

    With ``structural=False`` the structural edges (steps, membership, blockers) are only
    counted, which keeps the evidence-bearing edges readable.
    """
    lines = [
        f"Evidence graph of {g.graph['trace_id']} (case {g.graph['case_id']}, "
        f"proposal {g.graph['proposal_id']}): "
        f"{g.number_of_nodes()} nodes, {g.number_of_edges()} edges"
    ]
    by_type: dict[str, list[str]] = {}
    for node_id, attrs in g.nodes(data=True):
        by_type.setdefault(attrs["node_type"], []).append(node_id)
    lines.append("  Nodes")
    for node_type in NodeType:
        ids = sorted(by_type.get(node_type, ()), key=lambda n: _sort_key(g, n))
        if ids:
            lines.append(f"  [{node_type.value}] ({len(ids)})")
            lines += [_node_line(g, n) for n in ids]

    edges: dict[str, list[tuple[str, str, dict]]] = {}
    for src, dst, attrs in g.edges(data=True):
        edges.setdefault(attrs["edge_type"], []).append((src, dst, attrs))
    lines.append("  Edges")
    for edge_type in EdgeType:
        group = sorted(edges.get(edge_type, ()), key=lambda e: (e[0], e[1], e[2]["relation"]))
        lines.append(f"  [{edge_type.value}] ({len(group)})")
        if edge_type is EdgeType.STRUCTURAL and not structural:
            counts = Counter(attrs["relation"] for _, _, attrs in group)
            summary = ", ".join(f"{rel} x{n}" for rel, n in sorted(counts.items()))
            lines.append(f"    {summary or 'none'}")
            continue
        for src, dst, attrs in group:
            via = f"  (via {attrs['via']})" if attrs["via"] else ""
            lines.append(f"    {src} --{attrs['relation']}--> {dst}{via}")
    return "\n".join(lines)


def _evidence_lines(ev: EvidenceLineage, indent: str) -> list[str]:
    if not ev.resolved or ev.evidence is None:
        return [f"{indent}{ev.evidence_id}  NOT FOUND in this case: the citation dangles"]
    e = ev.evidence
    p = e.provenance
    lines = [
        f"{indent}{e.id}  {e.content!r}",
        f"{indent}  extracted: {p.extraction_method.value} by {p.extractor}@"
        f"{p.extractor_version}, {p.locator}, {describe_span(p.span)}",
    ]
    src = ev.source
    if src is not None and src.source is not None:
        s = src.source
        lines.append(
            f"{indent}  source:    {s.id}  {s.source_type}"
            + (f" from {s.issuer}" if s.issuer else "")
            + f", {s.content_hash[:19]}..."
        )
        if src.reliability is not None:
            r = src.reliability
            kind = "default prior, none declared" if r.is_default else "declared prior"
            lines.append(
                f"{indent}  reliability: {r.prior} mean {r.prior.mean:.2f} ({kind}; not calibrated)"
            )
    if ev.raw is not None:
        excerpt = f" -> {ev.raw.excerpt!r}" if ev.raw.excerpt is not None else ""
        lines.append(
            f"{indent}  raw:       {ev.raw.status.value.upper()}{excerpt} ({ev.raw.detail})"
        )
    return lines


def render_lineage(lin: ClaimLineage, indent: str = "") -> str:
    head = f"{indent}{lin.claim_id}  {lin.field} = {lin.value!r}" + (
        f" {lin.unit}" if lin.unit else ""
    )
    head += f"  [{lin.author} claim"
    if lin.verification:
        head += f", verification: {lin.verification}"
    if lin.derivation:
        head += f", derived by {lin.derivation}"
    head += "]"
    lines = [head]
    for ev in lin.evidence:
        lines.append(f"{indent}  cites/reads:")
        lines += _evidence_lines(ev, indent + "    ")
    for parent in lin.inputs:
        lines.append(f"{indent}  derived from:")
        lines.append(render_lineage(parent, indent + "    "))
    if not lin.evidence and not lin.inputs:
        lines.append(f"{indent}  (no evidence and no inputs)")
    return "\n".join(lines)


def _link_line(link: EvidenceLink) -> str:
    via = f" via {link.via}" if link.via else ""
    settled = ""
    if link.conflict_resolved is not None:
        settled = " (conflict resolved)" if link.conflict_resolved else " (conflict UNRESOLVED)"
    content = repr(link.content) if link.resolved else "NOT FOUND"
    return f"      {link.evidence_id}{via}{settled}: {content}"


def render_for_against(fa: ForAgainst) -> str:
    lines = [f"  {fa.claim_id}"]
    for title, links in (
        ("for", fa.for_),
        ("against", fa.against),
        ("cited, unverified", fa.cited_unverified),
    ):
        lines.append(f"    {title}: {len(links)}")
        lines += [_link_line(link) for link in links]
    return "\n".join(lines)


def to_node_link(g: nx.MultiDiGraph) -> dict:
    """Plain node-link dict, sorted, independent of NetworkX's own (version-dependent) export."""
    nodes = [{"id": n, **a} for n, a in sorted(g.nodes(data=True))]
    edges = sorted(
        ({"source": s, "target": t, "key": k, **a} for s, t, k, a in g.edges(keys=True, data=True)),
        key=lambda e: (e["source"], e["target"], e["key"]),
    )
    return {"graph": dict(sorted(g.graph.items())), "nodes": nodes, "edges": edges}


def to_node_link_json(g: nx.MultiDiGraph, indent: int | None = 2) -> str:
    return json.dumps(to_node_link(g), indent=indent, sort_keys=True, ensure_ascii=False)
