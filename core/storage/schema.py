"""SQLite tables for the evidence store, the source registry and the evidence graph (ADR-018).

SQLAlchemy Core, not the ORM: the records are frozen Pydantic contracts, so each row
keeps the record's JSON (re-validated on load) plus the few columns we look up by.
Timestamps stay inside the JSON as ISO strings, so no database datetime conversion
can alter them.
"""

from __future__ import annotations

from sqlalchemy import (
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
