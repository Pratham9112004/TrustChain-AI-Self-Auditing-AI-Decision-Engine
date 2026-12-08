"""SQLite tables for the evidence store, the source registry and the evidence graph (ADR-018).

SQLAlchemy Core, not the ORM: the records are frozen Pydantic contracts, so each row
keeps the record's JSON (re-validated on load) plus the few columns we look up by.
Timestamps stay inside the JSON as ISO strings, so no database datetime conversion
can alter them.
"""

from __future__ import annotations

from sqlalchemy import (
    DDL,
    Column,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    event,
)

metadata = MetaData()

# ------------------------------------------------------------------ evidence store

#: Raw source content, keyed by its own hash: the end of every lineage.
raw_contents = Table(
    "raw_contents",
    metadata,
    Column("content_hash", String, primary_key=True),
    Column("media_type", String, nullable=False),
    Column("text", Text, nullable=False),
)

sources = Table(
    "sources",
    metadata,
    Column("id", String, primary_key=True),
    Column("case_id", String, nullable=True, index=True),
    Column("content_hash", String, nullable=False, index=True),
    Column("json", Text, nullable=False),
)

evidence = Table(
    "evidence",
    metadata,
    Column("id", String, primary_key=True),
    Column("source_id", String, ForeignKey("sources.id"), nullable=False, index=True),
    Column("json", Text, nullable=False),
)

# ------------------------------------------------------------------ source registry

prior_snapshots = Table(
    "prior_snapshots",
    metadata,
    Column("version", String, primary_key=True),
    Column("seq", Integer, nullable=False, unique=True),
    Column("default_alpha", Float, nullable=False),
    Column("default_beta", Float, nullable=False),
)

source_priors = Table(
    "source_priors",
    metadata,
    Column("version", String, ForeignKey("prior_snapshots.version"), primary_key=True),
    Column("source_type", String, primary_key=True),
    Column("alpha", Float, nullable=False),
    Column("beta", Float, nullable=False),
    Column("note", Text, nullable=True),
)

# ------------------------------------------------------------------ evidence graph

#: The trace JSON is the source of truth; graph_nodes/graph_edges are a derived index.
traces = Table(
    "traces",
    metadata,
    Column("trace_id", String, primary_key=True),
    Column("case_id", String, nullable=False, index=True),
    Column("proposal_id", String, nullable=False),
    Column("graph_builder", String, nullable=False),
    Column("json", Text, nullable=False),
)

outcomes = Table(
    "outcomes",
    metadata,
    Column("id", String, primary_key=True),
    Column("trace_id", String, ForeignKey("traces.trace_id"), nullable=False, index=True),
    Column("json", Text, nullable=False),
)

# ------------------------------------------------------------------ outcome feedback

#: The auditor's reading of each outcome (ADR-037): one per trace, in arrival order.
feedback = Table(
    "feedback",
    metadata,
    Column("id", String, primary_key=True),
    Column("seq", Integer, nullable=False, unique=True),
    Column("outcome_id", String, ForeignKey("outcomes.id"), nullable=False, unique=True),
    Column("trace_id", String, ForeignKey("traces.trace_id"), nullable=False, unique=True),
    Column("raw_confidence", Float, nullable=False),
    Column("proposal_correct", Integer, nullable=True),  # 1 / 0, NULL = not judged
    Column("json", Text, nullable=False),
)

#: The learning ledger (ADR-040): every reliability update and calibration refit, with
#: before/after and the outcomes that triggered it. ``subject`` is the source type, or
#: 'confidence' for calibration; the latest entry per subject is the current state.
learning_ledger = Table(
    "learning_ledger",
    metadata,
    Column("id", String, primary_key=True),
    Column("seq", Integer, nullable=False, unique=True),
    Column("kind", String, nullable=False),
    Column("subject", String, nullable=False, index=True),
    Column("json", Text, nullable=False),
)

graph_nodes = Table(
    "graph_nodes",
    metadata,
    Column("trace_id", String, ForeignKey("traces.trace_id"), primary_key=True),
    Column("node_id", String, primary_key=True),
    Column("kind", String, nullable=False),
    Column("node_type", String, nullable=False, index=True),
    Column("attrs", Text, nullable=False),
)

graph_edges = Table(
    "graph_edges",
    metadata,
    Column("trace_id", String, ForeignKey("traces.trace_id"), primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column("src", String, nullable=False),
    Column("dst", String, nullable=False),
    Column("key", String, nullable=False),
    Column("relation", String, nullable=False),
    Column("edge_type", String, nullable=False, index=True),
    Column("via", String, nullable=True),
    Column("attrs", Text, nullable=False),
    UniqueConstraint("trace_id", "src", "dst", "key"),
    ForeignKeyConstraint(["trace_id", "src"], ["graph_nodes.trace_id", "graph_nodes.node_id"]),
    ForeignKeyConstraint(["trace_id", "dst"], ["graph_nodes.trace_id", "graph_nodes.node_id"]),
)

# ------------------------------------------------------------------ error attributions

#: Why a judged audit went wrong (ADR-044): one row per audit, reference mode and method
#: version (the ID is derived from those). ``seq`` keeps the order they were recorded in.
attributions = Table(
    "attributions",
    metadata,
    Column("id", String, primary_key=True),
    Column("seq", Integer, nullable=False, unique=True),
    Column("trace_id", String, ForeignKey("traces.trace_id"), nullable=False, index=True),
    Column("outcome_id", String, ForeignKey("outcomes.id"), nullable=False),
    Column("mode", String, nullable=False),
    Column("json", Text, nullable=False),
)

# ------------------------------------------------------------------ audit events

#: What happened to an audit after its verdict (ADR-057): human decisions, revisions,
#: record visibility, outcomes. Append-only; ``seq`` orders one audit's events.
audit_events = Table(
    "audit_events",
    metadata,
    Column("id", String, primary_key=True),
    Column("trace_id", String, ForeignKey("traces.trace_id"), nullable=False, index=True),
    Column("seq", Integer, nullable=False),
    Column("kind", String, nullable=False),
    Column("json", Text, nullable=False),
    UniqueConstraint("trace_id", "seq"),
)

# ------------------------------------------------------------------ tool captures

#: Tool calls and their results as the agent's harness observed them (ADR-064).
#: Append-only and logged; ``seq`` is the order they were recorded in.
captures = Table(
    "captures",
    metadata,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("id", String, nullable=False, unique=True),
    Column("session", String, nullable=False, index=True),
    Column("tool", String, nullable=False),
    Column("target", Text),
    Column("json", Text, nullable=False),
)

# ------------------------------------------------------------------ audit artifacts

#: Every input and stage output of an audit run, as canonical JSON with its hash
#: (ADR-033). The trace assembler builds the trace only from these rows.
audit_artifacts = Table(
    "audit_artifacts",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("slot", String, primary_key=True),
    Column("seq", Integer, nullable=False),
    Column("stage", String, nullable=False),
    Column("content_hash", String, nullable=False),
    Column("json", Text, nullable=False),
)

# ------------------------------------------------------------------ audit log

#: Append-only, hash-chained log of what was recorded (ADR-035). Each entry hashes the
#: previous entry's hash, so changing, removing or reordering any entry breaks the chain.
audit_log = Table(
    "audit_log",
    metadata,
    Column("seq", Integer, primary_key=True, autoincrement=False),
    Column("kind", String, nullable=False),
    Column("ref_id", String, nullable=False, index=True),
    Column("payload_hash", String, nullable=False),
    Column("prev_hash", String, nullable=False),
    Column("entry_hash", String, nullable=False, unique=True),
    Column("recorded_at", String, nullable=False),
)

# ------------------------------------------------------------------ LLM response cache

#: One row per distinct LLM request (ADR-022). The key hashes provider, model, prompt
#: version and the full request, so a replay of the same audit gets the same answer.
llm_cache = Table(
    "llm_cache",
    metadata,
    Column("key", String, primary_key=True),
    Column("provider", String, nullable=False),
    Column("model", String, nullable=False),
    Column("prompt_version", String, nullable=False, index=True),
    Column("request", Text, nullable=False),
    Column("response", Text, nullable=False),
)

# ------------------------------------------------------------------ append-only guards

#: Tables whose rows are never changed or removed once written (ADR-035). The triggers
#: are defence in depth: ``core.ledger.verify_log`` checks the bytes and does not rely
#: on them.
APPEND_ONLY = (
    audit_log,
    traces,
    outcomes,
    feedback,
    learning_ledger,
    attributions,
    audit_events,
    captures,
)

for _table in APPEND_ONLY:
    for _op in ("UPDATE", "DELETE"):
        event.listen(
            _table,
            "after_create",
            DDL(
                f"CREATE TRIGGER IF NOT EXISTS {_table.name}_no_{_op.lower()} "
                f"BEFORE {_op} ON {_table.name} "
                f"BEGIN SELECT RAISE(ABORT, '{_table.name} is append-only'); END"
            ),
        )
