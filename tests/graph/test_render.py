"""Text rendering and node-link export."""

from __future__ import annotations

import json

from core.evidence import SourceRegistry
from core.graph import (
    build_graph,
    evidence_for_against,
    lineage,
    render_for_against,
    render_graph,
    render_lineage,
    to_node_link_json,
)
from tests.graph.builders import GHOST, conflict_trace, example_outcome, example_trace, live_audit


def test_render_graph_groups_nodes_and_edges():
    text = render_graph(build_graph(example_trace(), [example_outcome()]), structural=True)
    assert text.startswith("Evidence graph of trc_dec_2026_0042_a1")
    for header in ("[evidence]", "[claim]", "[policy]", "[verdict]", "[outcome]", "[step]"):
        assert header in text
    assert "ev_vendor_sla_letter" in text and "[UNRESOLVED]" in text
    assert "ev_billing_allocations --contradicts--> clm_budget  (via cf_budget)" in text
    assert "step_09_decide --step_output--> vd_dec_2026_0042" in text
    assert text.index("1. resolve_references") < text.index("9. decide")
    text.encode("ascii")  # the example's data is ASCII, so the whole rendering is


def test_render_graph_can_summarise_structural_edges():
    text = render_graph(build_graph(example_trace()), structural=False)
    assert "step_input x33" in text
    assert "--step_output-->" not in text


def test_render_empty_groups():
    trace, _ = live_audit()
    text = render_graph(build_graph(trace), structural=False)
    assert "[supports] (1)" in text and "[contradicts] (0)" in text


def test_render_lineage():
    trace, store = live_audit()
    g = build_graph(trace)
    registry = SourceRegistry.from_mapping({"priors": {"receipt": {"alpha": 8, "beta": 2}}})
    text = render_lineage(lineage(g, "clm_sum", raw=store, registry=registry))
    assert "derived by sum_v1" in text
    assert "derived from:" in text
    assert "VERIFIED -> 'Total: 412.50 EUR'" in text
    assert "Beta(8, 2) mean 0.80 (declared prior; not calibrated)" in text
    assert "default prior, none declared" in text
    ghost = render_lineage(lineage(g, "clm_ghost"))
    assert f"{GHOST}  NOT FOUND in this case" in ghost


def test_render_lineage_of_an_observation_without_raw():
    text = render_lineage(lineage(build_graph(example_trace()), "obs_budget"))
    assert "[auditor claim]" in text
    assert "RAW_NOT_IN_STORE" in text
    assert "no span" in text


def test_render_for_against():
    g = build_graph(example_trace())
    text = render_for_against(evidence_for_against(g, "clm_budget"))
    assert "for: 1" in text and "against: 1" in text
    assert "ev_billing_allocations via cf_budget (conflict UNRESOLVED)" in text
    resolved = render_for_against(evidence_for_against(build_graph(conflict_trace()), "clm_x"))
    assert "(conflict resolved)" in resolved
    ghost = render_for_against(evidence_for_against(g, "clm_support_tier"))
    assert "ev_vendor_sla_letter: NOT FOUND" in ghost


def test_node_link_json_is_complete_and_sorted():
    g = build_graph(example_trace())
    data = json.loads(to_node_link_json(g))
    assert data["graph"]["trace_id"] == "trc_dec_2026_0042_a1"
    assert len(data["nodes"]) == g.number_of_nodes()
    assert len(data["edges"]) == g.number_of_edges()
    assert [n["id"] for n in data["nodes"]] == sorted(n["id"] for n in data["nodes"])
    assert to_node_link_json(g, indent=None) == to_node_link_json(
        build_graph(example_trace()), None
    )


def test_render_lineage_edge_cases():
    """Hand-built lineages: a claim with nothing behind it, evidence without source or raw."""
    from core.graph import ClaimLineage, EvidenceLineage
    from tests.engine.builders import evidence

    bare = ClaimLineage("clm_x", "agent", "x.a", 1, None, "ungrounded", None)
    assert "(no evidence and no inputs)" in render_lineage(bare)
    orphan = ClaimLineage(
        "clm_y",
        "agent",
        "x.a",
        1,
        None,
        None,
        None,
        evidence=(EvidenceLineage("ev_1", True, evidence()),),
    )
    text = render_lineage(orphan)
    assert "ev_1  'amount: 10'" in text
    assert "source:" not in text and "raw:" not in text
