"""build_graph: the trace as a two-level NetworkX graph, and the interpreted edges."""

from __future__ import annotations

import pytest

from core.contracts import EdgeRelation, IdPrefix, Outcome, kind_of
from core.graph import (
    NODE_TYPES,
    OWNERS,
    BuilderRelation,
    EdgeType,
    NodeType,
    Owner,
    attach_outcome,
    build_graph,
    edge_key,
    edge_type_of,
    to_node_link,
)
from tests.graph.builders import (
    GHOST,
    conflict_trace,
    contradicted_trace,
    example_outcome,
    example_trace,
    live_audit,
)


def edges_of(g, edge_type: EdgeType) -> set[tuple[str, str, str | None]]:
    return {(s, d, a["via"]) for s, d, a in g.edges(data=True) if a["edge_type"] == edge_type}


# ---------------------------------------------------------------- vocabulary


def test_every_graph_prefix_has_a_type_and_an_owner():
    graph_prefixes = set(IdPrefix) - {
        IdPrefix.TRACE,
        IdPrefix.RUN,
        IdPrefix.ATTRIBUTION,
        IdPrefix.FEEDBACK,
        IdPrefix.LEARNING_UPDATE,
        IdPrefix.CORRECTION,
        IdPrefix.EVENT,
        IdPrefix.CAPTURE,  # a capture enters an audit as an ordinary source
    }
    assert set(NODE_TYPES) == graph_prefixes
    assert set(OWNERS) == graph_prefixes
    brief = {"evidence", "claim", "policy", "verdict", "outcome"}
    assert brief <= {t.value for t in NodeType}


@pytest.mark.parametrize(
    ("relation", "source", "expected"),
    [
        (BuilderRelation.SUPPORTS, IdPrefix.EVIDENCE, EdgeType.SUPPORTS),
        (BuilderRelation.CONTRADICTS, IdPrefix.EVIDENCE, EdgeType.CONTRADICTS),
        (BuilderRelation.CONSTRAINED_BY, IdPrefix.VERDICT, EdgeType.CONSTRAINED_BY),
        (EdgeRelation.EVALUATES, IdPrefix.POLICY_RESULT, EdgeType.CONSTRAINED_BY),
        (EdgeRelation.REQUIRED_BY, IdPrefix.MISSING_INFO, EdgeType.CONSTRAINED_BY),
        (EdgeRelation.EXCERPT_OF, IdPrefix.EVIDENCE, EdgeType.DERIVED_FROM),
        (EdgeRelation.DERIVED_FROM, IdPrefix.OBSERVATION, EdgeType.DERIVED_FROM),
        (EdgeRelation.SUPPORTED_BY, IdPrefix.OBSERVATION, EdgeType.DERIVED_FROM),
        (EdgeRelation.SUPPORTED_BY, IdPrefix.AGENT_CLAIM, EdgeType.CITES),
        (EdgeRelation.REFERENCES, IdPrefix.PROPOSAL, EdgeType.CITES),
        (EdgeRelation.CITES, IdPrefix.PROPOSAL, EdgeType.CITES),
        (EdgeRelation.CITES, IdPrefix.VERDICT, EdgeType.STRUCTURAL),
        (EdgeRelation.STEP_OUTPUT, IdPrefix.STEP, EdgeType.STRUCTURAL),
        (BuilderRelation.OUTCOME_OF, IdPrefix.OUTCOME, EdgeType.STRUCTURAL),
    ],
)
def test_edge_type_mapping(relation, source, expected):
    assert edge_type_of(relation, source) is expected


def test_edge_keys():
    assert edge_key("cites", None) == "cites"
    assert edge_key("supports", "cv_1") == "supports@cv_1"


# ---------------------------------------------------------------- projection of the trace


def test_every_trace_node_is_a_graph_node_with_its_payload():
    trace = example_trace()
    g = build_graph(trace)
    for node_id, node in trace.nodes().items():
        a = g.nodes[node_id]
        kind = kind_of(node_id)
        assert a["kind"] == kind.value
        assert a["node_type"] == NODE_TYPES[kind].value
        assert a["owner"] == OWNERS[kind].value
        assert a["resolved"] is True
        assert a["data"] == node.model_dump(mode="json")
        assert a["label"]
    assert g.graph == {
        "trace_id": trace.trace_id,
        "case_id": trace.case_id,
        "proposal_id": trace.proposal.id,
        "builder": "graph_builder@0.3.0",
    }


def test_every_reference_is_a_graph_edge():
    trace = example_trace()
    g = build_graph(trace)
    for e in trace.references():
        a = g.edges[e.source, e.target, e.relation.value]
        assert a["relation"] == e.relation.value
        assert a["edge_type"] == edge_type_of(e.relation.value, kind_of(e.source)).value
        assert a["via"] is None


def test_unresolved_agent_references_become_placeholders():
    g = build_graph(example_trace())
    ghost = g.nodes["ev_vendor_sla_letter"]
    assert ghost["resolved"] is False
    assert ghost["data"] is None
    assert ghost["node_type"] == NodeType.EVIDENCE
    assert g.has_edge("clm_support_tier", "ev_vendor_sla_letter")


def test_build_is_deterministic():
    trace = example_trace()
    assert to_node_link(build_graph(trace)) == to_node_link(build_graph(trace))


# ---------------------------------------------------------------- interpreted edges


def test_example_supports_come_from_verifications_and_observations():
    g = build_graph(example_trace())
    assert edges_of(g, EdgeType.SUPPORTS) == {
        ("ev_requirements_budget", "clm_budget", "cv_budget"),
        ("ev_registry_cost", "clm_monthly_cost", "cv_monthly_cost"),
        ("ev_requirements_budget", "obs_budget", "obs_budget"),
        ("ev_billing_allocations", "obs_budget_allocations", "obs_budget_allocations"),
        ("ev_registry_cost", "obs_monthly_cost", "obs_monthly_cost"),
    }


def test_example_conflict_contradicts_through_derivations():
    g = build_graph(example_trace())
    assert edges_of(g, EdgeType.CONTRADICTS) == {
        # bank payroll (behind the derived obs_budget_from_billing) vs the paystub figure
        ("ev_billing_allocations", "clm_budget", "cf_budget"),
        ("ev_billing_allocations", "obs_budget", "cf_budget"),
        ("ev_requirements_budget", "obs_budget_from_billing", "cf_budget"),
    }
    for s, d, a in g.edges(data=True):
        if a["edge_type"] == EdgeType.CONTRADICTS:
            assert a["resolved"] is False, (s, d)


def test_example_constrained_by():
    g = build_graph(example_trace())
    builder_edges = {
        (s, d, v)
        for s, d, v in edges_of(g, EdgeType.CONSTRAINED_BY)
        if v is not None  # leave out the trace's own evaluates/required_by edges
    }
    assert builder_edges == {
        ("obs_cost_share", "rule_service.max_cost_share", "pr_max_cost_share"),
        ("obs_budget", "rule_service.min_budget", "pr_min_budget"),
        ("obs_budget_from_billing", "rule_service.min_budget", "pr_min_budget"),
        ("vd_dec_2026_0042", "rule_service.max_cost_share", "pr_max_cost_share"),
        ("vd_dec_2026_0042", "rule_service.min_budget", "pr_min_budget"),
        ("vd_dec_2026_0042", "rule_service.support_tier", "pr_support_tier"),
    }
    assert ("pr_max_cost_share", "rule_service.max_cost_share", None) in edges_of(
        g, EdgeType.CONSTRAINED_BY
    )
    assert ("mi_support_tier", "rule_service.support_tier", None) in edges_of(
        g, EdgeType.CONSTRAINED_BY
    )


def test_a_contradicted_verification_contradicts_the_claim():
    g = build_graph(contradicted_trace())
    assert edges_of(g, EdgeType.CONTRADICTS) == {("ev_1", "clm_x", "cv_x")}
    assert ("ev_1", "clm_x", "cv_x") not in edges_of(g, EdgeType.SUPPORTS)


def test_value_mismatch_contradicts_only_disagreeing_claims():
    g = build_graph(conflict_trace())
    assert edges_of(g, EdgeType.CONTRADICTS) == {
        ("ev_2", "clm_x", "cf_xy"),
        ("ev_2", "obs_x", "cf_xy"),
        ("ev_1", "obs_y", "cf_xy"),
    }
    assert all(
        a["resolved"] is True
        for _, _, a in g.edges(data=True)
        if a["edge_type"] == EdgeType.CONTRADICTS
    )


def test_agreeing_values_in_a_value_mismatch_produce_no_contradiction():
    g = build_graph(conflict_trace(y_value=10))
    assert edges_of(g, EdgeType.CONTRADICTS) == set()


def test_cross_field_conflicts_contradict_every_other_member():
    g = build_graph(conflict_trace(kind="cross_field_inconsistency", y_field="y.total", y_value=10))
    assert edges_of(g, EdgeType.CONTRADICTS) == {
        ("ev_2", "clm_x", "cf_xy"),
        ("ev_2", "obs_x", "cf_xy"),
        ("ev_1", "obs_y", "cf_xy"),
    }


def test_weighed_conflicts_contradict_across_sides_only():
    """Kit case A: the agent's cost share (from the register's cost) and the auditor's share
    from the same reading are on one side; the registry-based share on the other. Only the
    registry's evidence contradicts the agent's claim; the shared requirements do not."""
    from tests.kit import service

    trace = service.run_policy()["A"].trace
    (share,) = (cf for cf in trace.conflicts if cf.fields == ("service.cost_share",))
    (registry_cost,) = next(
        o.evidence_ids
        for o in trace.observations
        if o.field == "service.monthly_cost" and o.value == 2400
    )
    g = build_graph(trace)
    into_claim = {(ev, via) for ev, c, via in edges_of(g, EdgeType.CONTRADICTS) if c == "clm_share"}
    assert into_claim == {(registry_cost, share.id)}


def test_unresolved_conflict_edges_say_so():
    g = build_graph(conflict_trace(resolved=False))
    flags = {a["resolved"] for _, _, a in g.edges(data=True) if a["edge_type"] == "contradicts"}
    assert flags == {False}


def test_live_audit_stance_edges_come_from_the_verifier_not_the_citations():
    """Honesty: only a verified claim gets a stance edge, from the evidence it was quoted in.

    ``clm_amount`` (412.5) is supported by its JSON excerpt; ``clm_total`` cites the text
    excerpt too, but no verifier could settle a free-text value, so it gets no edge.
    """
    trace, _ = live_audit()
    g = build_graph(trace)
    (amount_ev,) = trace.verification_of("clm_amount").checked_evidence_ids
    assert {(s, d) for s, d, _ in edges_of(g, EdgeType.SUPPORTS)} == {(amount_ev, "clm_amount")}
    assert edges_of(g, EdgeType.CONTRADICTS) == set()
    cites = {(s, d) for s, d, _ in edges_of(g, EdgeType.CITES)}
    assert ("clm_ghost", GHOST) in cites
    assert g.nodes[GHOST]["resolved"] is False
    assert {"clm_total", "clm_amount"} <= {s for s, _ in cites}


# ---------------------------------------------------------------- outcomes


def test_outcome_attaches_to_the_verdict():
    trace, outcome = example_trace(), example_outcome()
    g = build_graph(trace, [outcome])
    a = g.nodes[outcome.id]
    assert a["node_type"] == NodeType.OUTCOME
    assert a["owner"] == Owner.FEEDBACK
    assert a["label"] == "service.rollback_90d = True"
    edge = g.edges[outcome.id, trace.verdict.id, "outcome_of"]
    assert edge["edge_type"] == EdgeType.STRUCTURAL
    attach_outcome(g, trace, outcome)  # same outcome again: no change
    assert g.number_of_nodes() == build_graph(trace, [outcome]).number_of_nodes()


def test_outcome_for_another_trace_is_refused():
    outcome = example_outcome().model_copy(update={"trace_id": "trc_other"})
    with pytest.raises(ValueError, match=r"outcome.trace_id"):
        build_graph(example_trace(), [outcome])


def test_a_different_outcome_under_the_same_id_is_refused():
    trace, outcome = example_trace(), example_outcome()
    g = build_graph(trace, [outcome])
    other = Outcome.model_validate({**outcome.model_dump(), "actual": False})
    with pytest.raises(ValueError, match="different content"):
        attach_outcome(g, trace, other)


def test_evidence_basis_ignores_unknown_claims_and_cycles():
    from core.graph.build import _evidence_basis
    from tests.engine.builders import claim

    a = claim("clm_a", "ev_1").model_copy(update={"evidence_ids": ("ev_1", "ev_x")})
    assert _evidence_basis("clm_missing", {}, set()) == []
    assert _evidence_basis("clm_a", {"clm_a": a}, {"ev_1"}) == ["ev_1"]  # ev_x unresolved
    assert _evidence_basis("clm_a", {"clm_a": a}, {"ev_1"}, frozenset({"clm_a"})) == []


def test_warnings_are_structural_edges_from_the_verdict():
    trace = example_trace()
    assert trace.verdict.warnings, "the example carries a warning"
    g = build_graph(trace)
    for w in trace.verdict.warnings:
        edge = g.edges[trace.verdict.id, w.subject, EdgeRelation.WARNED_BY.value]
        assert edge["edge_type"] == "structural"
