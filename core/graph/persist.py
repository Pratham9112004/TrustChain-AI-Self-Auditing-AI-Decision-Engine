"""GraphRepository: audits and their evidence graphs in SQLite (ADR-018).

- The **trace JSON is the source of truth.** It is stored verbatim and re-validated on
  load (every integrity check of ``AuditTrace``, including the input hashes), so an edited
  row is detected, not believed.
- ``graph_nodes``/``graph_edges`` are a **derived index** written from ``build_graph`` in
  the same transaction. They make the graph queryable with SQL and loadable without
  re-validating the trace. ``verify_index`` rebuilds the graph from the trace and compares.
- Outcomes are appended (ADR-009); the trace itself is never rewritten.
- Every stored trace and outcome gets an entry in the hash-chained audit log, in the same
  transaction (ADR-035), so ``core.ledger.verify_log`` can detect any later change.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime

import networkx as nx
from sqlalchemy import Connection, func, insert, select

from core.contracts import AuditTrace, Outcome, canonical_json
from core.graph.build import attach_outcome, build_graph
from core.graph.model import GRAPH_BUILDER_VERSION
from core.graph.render import to_node_link
from core.ledger import AuditLog, EntryKind
from core.storage import Database
from core.storage import schema as t

_NODE_COLUMNS = ("kind", "node_type")
_EDGE_COLUMNS = ("relation", "edge_type", "via")


class GraphStoreError(ValueError):
    """A write that would contradict what is stored."""


def _write_graph(conn: Connection, trace_id: str, g: nx.MultiDiGraph, first_seq: int = 0) -> None:
    existing = {
        r.node_id
        for r in conn.execute(
            select(t.graph_nodes.c.node_id).where(t.graph_nodes.c.trace_id == trace_id)
        )
    }
    node_rows = [
        {
            "trace_id": trace_id,
            "node_id": n,
            "kind": a["kind"],
            "node_type": a["node_type"],
            "attrs": canonical_json({k: v for k, v in a.items() if k not in _NODE_COLUMNS}),
        }
        for n, a in g.nodes(data=True)
        if n not in existing
    ]
    if node_rows:
        conn.execute(insert(t.graph_nodes), node_rows)
    edge_rows = [
        {
            "trace_id": trace_id,
            "seq": first_seq + i,
            "src": s,
            "dst": d,
            "key": k,
            "relation": a["relation"],
            "edge_type": a["edge_type"],
            "via": a["via"],
            "attrs": canonical_json({x: v for x, v in a.items() if x not in _EDGE_COLUMNS}),
        }
        for i, (s, d, k, a) in enumerate(g.edges(keys=True, data=True))
    ]
    if edge_rows:
        conn.execute(insert(t.graph_edges), edge_rows)


class GraphRepository:
    def __init__(self, db: Database, *, clock: Callable[[], datetime] | None = None) -> None:
        """``clock`` stamps the audit-log entries (wall clock by default)."""
        self._db = db
        self.database = db
        self.log = AuditLog(db) if clock is None else AuditLog(db, clock)

    # ------------------------------------------------------------------ writes

    def save(self, trace: AuditTrace) -> nx.MultiDiGraph:
        """Store a trace and its graph; refuses a different audit under the same trace ID.

        A replay of a stored audit (equal ``replay_view()``, ADR-010) is a no-op: only the
        run metadata differs, and the first stored run is kept.
        """
        stored = self._trace_json(trace.trace_id)
        new_json = trace.model_dump_json()
        if stored is not None:
            if AuditTrace.model_validate_json(stored).replay_view() != trace.replay_view():
                raise GraphStoreError(
                    f"trace {trace.trace_id} is already stored with other content"
                )
            return self.load_graph(trace.trace_id)
        g = build_graph(trace)
        with self._db.engine.begin() as conn:
            conn.execute(
                insert(t.traces).values(
                    trace_id=trace.trace_id,
                    case_id=trace.case_id,
                    proposal_id=trace.proposal.id,
                    graph_builder=GRAPH_BUILDER_VERSION,
                    json=new_json,
                )
            )
            _write_graph(conn, trace.trace_id, g)
            self.log.append(conn, EntryKind.TRACE, trace.trace_id, new_json)
        return g

    def add_outcome(self, outcome: Outcome) -> None:
        """Append an outcome to a stored audit (checked with ``validate_feedback``)."""
        trace = self.load_trace(outcome.trace_id)
        with self._db.engine.begin() as conn:
            row = conn.execute(
                select(t.outcomes.c.json).where(t.outcomes.c.id == outcome.id)
            ).first()
            if row is not None:
                if Outcome.model_validate_json(row.json) != outcome:
                    raise GraphStoreError(
                        f"outcome {outcome.id} is already stored with other content"
                    )
                return
            g = nx.MultiDiGraph()
            g.add_node(trace.verdict.id)  # already stored; only the new node and edge are written
            attach_outcome(g, trace, outcome)
            next_seq = conn.execute(
                select(func.coalesce(func.max(t.graph_edges.c.seq), -1)).where(
                    t.graph_edges.c.trace_id == trace.trace_id
                )
            ).scalar()
            outcome_json = outcome.model_dump_json()
            conn.execute(
                insert(t.outcomes).values(
                    id=outcome.id, trace_id=outcome.trace_id, json=outcome_json
                )
            )
            _write_graph(conn, trace.trace_id, g, first_seq=next_seq + 1)
            self.log.append(conn, EntryKind.OUTCOME, outcome.id, outcome_json)

    # ------------------------------------------------------------------ reads

    def _trace_json(self, trace_id: str) -> str | None:
        with self._db.engine.connect() as conn:
            row = conn.execute(
                select(t.traces.c.json).where(t.traces.c.trace_id == trace_id)
            ).first()
        return row.json if row is not None else None

    def trace_ids(self) -> tuple[str, ...]:
        with self._db.engine.connect() as conn:
            rows = conn.execute(select(t.traces.c.trace_id).order_by(t.traces.c.trace_id)).all()
        return tuple(r.trace_id for r in rows)

    def load_trace(self, trace_id: str) -> AuditTrace:
        """The stored trace, re-validated (raises if the row was tampered with)."""
        stored = self._trace_json(trace_id)
        if stored is None:
            raise KeyError(f"no stored trace {trace_id}")
        return AuditTrace.model_validate_json(stored)

    def load_outcomes(self, trace_id: str) -> tuple[Outcome, ...]:
        with self._db.engine.connect() as conn:
            rows = conn.execute(
                select(t.outcomes.c.json)
                .where(t.outcomes.c.trace_id == trace_id)
                .order_by(t.outcomes.c.id)
            ).all()
        return tuple(Outcome.model_validate_json(r.json) for r in rows)

    def load_graph(self, trace_id: str) -> nx.MultiDiGraph:
        """The graph from the index tables (fast; does not re-validate the trace)."""
        with self._db.engine.connect() as conn:
            head = conn.execute(select(t.traces).where(t.traces.c.trace_id == trace_id)).first()
            if head is None:
                raise KeyError(f"no stored trace {trace_id}")
            nodes = conn.execute(
                select(t.graph_nodes)
                .where(t.graph_nodes.c.trace_id == trace_id)
                .order_by(t.graph_nodes.c.node_id)
            ).all()
            edges = conn.execute(
                select(t.graph_edges)
                .where(t.graph_edges.c.trace_id == trace_id)
                .order_by(t.graph_edges.c.seq)
            ).all()
        g = nx.MultiDiGraph(
            trace_id=head.trace_id,
            case_id=head.case_id,
            proposal_id=head.proposal_id,
            builder=head.graph_builder,
        )
        for r in nodes:
            g.add_node(r.node_id, kind=r.kind, node_type=r.node_type, **json.loads(r.attrs))
        for r in edges:
            g.add_edge(
                r.src,
                r.dst,
                key=r.key,
                relation=r.relation,
                edge_type=r.edge_type,
                via=r.via,
                **json.loads(r.attrs),
            )
        return g

    def verify_index(self, trace_id: str) -> bool:
        """True if the stored graph equals the graph rebuilt from the (re-validated) trace."""
        trace = self.load_trace(trace_id)
        expected = build_graph(trace, self.load_outcomes(trace_id))
        return to_node_link(self.load_graph(trace_id)) == to_node_link(expected)
