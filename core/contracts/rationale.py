"""Human-readable explanations with machine-checkable citations (principle 7)."""

from __future__ import annotations

import re

from pydantic import Field, model_validator

from core.contracts.common import Contract, NonEmptyText, Slug, Version
from core.contracts.ids import GRAPH_NODE_PREFIXES, ID_BODY, GraphNodeId

#: An inline citation: a graph node ID in square brackets, e.g. ``[ev_requirements_budget]``.
CITATION_RE = re.compile(
    r"\[((?:" + "|".join(p.value for p in GRAPH_NODE_PREFIXES) + r")_" + ID_BODY + r")\]"
)


class Rationale(Contract):
    """Free text plus the node IDs it cites. It explains; it never decides.

    Inline citations are written ``[ev_xxx]``, and every one must also be listed in
    ``cited_ids``. Whether the cited IDs *exist* is checked by the trace: strictly for
    the auditor's own rationale, and as an audit finding for the agent's (ADR-006).
    """

    text: NonEmptyText
    cited_ids: tuple[GraphNodeId, ...] = ()
    generator: Slug | None = Field(
        default=None,
        description="'template' or 'llm:<model-id>'. Required for verdicts.",
    )
    generator_version: Version | None = None

    @model_validator(mode="after")
    def _well_formed(self) -> Rationale:
        undeclared = set(CITATION_RE.findall(self.text)) - set(self.cited_ids)
        if undeclared:
            raise ValueError(f"rationale cites undeclared ids: {sorted(undeclared)}")
        if len(set(self.cited_ids)) != len(self.cited_ids):
            raise ValueError("rationale lists a cited id twice")
        if (self.generator is None) != (self.generator_version is None):
            raise ValueError("rationale generator and generator_version go together")
        return self
