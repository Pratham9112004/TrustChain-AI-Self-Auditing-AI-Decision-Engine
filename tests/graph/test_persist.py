"""GraphRepository: traces and graphs in SQLite, outcomes appended, tampering detected."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, update

from core.contracts import Outcome
from core.graph import GraphRepository, GraphStoreError, build_graph, to_node_link
from core.storage import Database
from core.storage import schema as t
from tests.contracts.builders import build, load_example
from tests.graph.builders import example_outcome, example_trace, live_audit


@pytest.fixture
def db():
    with Database() as database:
        yield database


def test_save_and_load_round_trip(db):
    trace = example_trace()
    repo = GraphRepository(db)
    saved = repo.save(trace)
    assert to_node_link(saved) == to_node_link(build_graph(trace))
    assert to_node_link(repo.load_graph(trace.trace_id)) == to_node_link(saved)
    assert repo.load_trace(trace.trace_id) == trace
    assert repo.trace_ids() == (trace.trace_id,)
    assert repo.verify_index(trace.trace_id)


def test_save_is_idempotent(db):
    trace = example_trace()
    repo = GraphRepository(db)
    repo.save(trace)
    again = repo.save(trace)
    assert to_node_link(again) == to_node_link(build_graph(trace))
    with db.engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(t.traces)).scalar() == 1


def test_a_different_trace_under_the_same_id_is_refused(db):
    repo = GraphRepository(db)
    repo.save(example_trace())
    other = load_example("audit_trace")
    other["proposal"]["context"]["channel"] = "branch"
    with pytest.raises(GraphStoreError, match="already stored with other content"):
        repo.save(build(other))


def test_unknown_traces(db):
    repo = GraphRepository(db)
    with pytest.raises(KeyError):
        repo.load_trace("trc_nope")
    with pytest.raises(KeyError):
        repo.load_graph("trc_nope")


def test_a_tampered_trace_row_fails_to_load(db):
    trace = example_trace()
    repo = GraphRepository(db)
    repo.save(trace)
    forged = trace.model_dump_json().replace('"approve"', '"deny"', 1)
    with db.engine.begin() as conn:
        conn.exec_driver_sql("DROP TRIGGER traces_no_update")  # an attacker with file access
        conn.execute(update(t.traces).values(json=forged))
    with pytest.raises(ValidationError):
        repo.load_trace(trace.trace_id)


def test_a_tampered_index_is_detected(db):
    trace = example_trace()
    repo = GraphRepository(db)
    repo.save(trace)
    with db.engine.begin() as conn:
        conn.execute(
            update(t.graph_edges)
            .where(t.graph_edges.c.edge_type == "contradicts")
            .values(edge_type="supports")
        )
    assert not repo.verify_index(trace.trace_id)


def test_the_index_is_queryable_with_sql(db):
    trace = example_trace()
    GraphRepository(db).save(trace)
    with db.engine.connect() as conn:
        contradicting = conn.execute(
            select(t.graph_edges.c.src, t.graph_edges.c.dst)
            .where(t.graph_edges.c.edge_type == "contradicts")
            .order_by(t.graph_edges.c.src, t.graph_edges.c.dst)
        ).all()
    assert [tuple(r) for r in contradicting] == [
        ("ev_billing_allocations", "clm_budget"),
        ("ev_billing_allocations", "obs_budget"),
        ("ev_requirements_budget", "obs_budget_from_billing"),
    ]


def test_outcomes_are_appended(db):
    trace, outcome = example_trace(), example_outcome()
    repo = GraphRepository(db)
    repo.save(trace)
    repo.add_outcome(outcome)
    repo.add_outcome(outcome)  # idempotent
    assert repo.load_outcomes(trace.trace_id) == (outcome,)
    g = repo.load_graph(trace.trace_id)
    assert g.nodes[outcome.id]["node_type"] == "outcome"
    assert g.has_edge(outcome.id, trace.verdict.id, "outcome_of")
    assert to_node_link(g) == to_node_link(build_graph(trace, [outcome]))
    assert repo.verify_index(trace.trace_id)
    assert repo.load_trace(trace.trace_id) == trace  # the trace itself never changes


def test_bad_outcomes_are_refused_and_nothing_is_written(db):
    trace, outcome = example_trace(), example_outcome()
    repo = GraphRepository(db)
    repo.save(trace)
    with pytest.raises(KeyError):
        repo.add_outcome(outcome.model_copy(update={"trace_id": "trc_nope"}))
    with pytest.raises(ValueError, match="case_id"):
        repo.add_outcome(outcome.model_copy(update={"case_id": "OTHER"}))
    assert repo.load_outcomes(trace.trace_id) == ()
    repo.add_outcome(outcome)
    changed = Outcome.model_validate({**outcome.model_dump(), "actual": False})
    with pytest.raises(GraphStoreError, match="other content"):
        repo.add_outcome(changed)


def test_several_traces_share_one_database(db):
    repo = GraphRepository(db)
    example = example_trace()
    live, _ = live_audit()
    repo.save(example)
    repo.save(live)
    assert repo.trace_ids() == tuple(sorted([example.trace_id, live.trace_id]))
    assert repo.verify_index(example.trace_id) and repo.verify_index(live.trace_id)


def test_graphs_survive_reopening_the_file(tmp_path):
    path = str(tmp_path / "graph.db")
    trace = example_trace()
    with Database.at(path) as db:
        GraphRepository(db).save(trace)
    with Database.at(path) as db:
        repo = GraphRepository(db)
        assert to_node_link(repo.load_graph(trace.trace_id)) == to_node_link(build_graph(trace))


def test_a_replay_of_a_stored_audit_is_a_no_op(db):
    """Same inputs -> same trace ID; only ``run`` differs (ADR-010), so the first run is kept."""
    first, _ = live_audit()
    replay, _ = live_audit()
    assert first.trace_id == replay.trace_id
    assert first.run != replay.run
    repo = GraphRepository(db)
    repo.save(first)
    repo.save(replay)
    assert repo.load_trace(first.trace_id).run == first.run
