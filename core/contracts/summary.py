"""AuditSummary: a plain-language account of an audit, every sentence cited (ADR-034).

The summary explains a finished audit to a person; it never feeds the verdict. Whoever
writes it (a template or an LLM), the same rules hold, and they are checked here and,
against the graph, by the trace (principle 9):

- every inline citation ``[id]`` is listed in ``cited_ids`` and vice versa;
- every sentence carries at least one citation;
- (trace) every cited ID is a node of the trace, the verdict is cited, every blocker
  subject that is a node is cited, and the text names the verdict code and no other.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import Field, model_validator

from core.contracts.common import Contract, NonEmptyText, Slug, Version
from core.contracts.ids import GraphNodeId
from core.contracts.rationale import CITATION_RE

#: Sentence boundary: end punctuation followed by whitespace. IDs and decimals contain
#: dots but never a dot followed by a space, so they don't split a sentence.
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


class SummaryFallback(StrEnum):
    """Why an LLM-written summary was rejected and the template used instead."""

    LLM_ABSTAINED = "llm_abstained"  # the model returned no summary
    LLM_MALFORMED_RESPONSE = "llm_malformed_response"  # not the JSON asked for
    UNKNOWN_CITATION = "unknown_citation"  # cites an ID that is not in the trace
    UNCITED_SENTENCE = "uncited_sentence"  # a sentence without any citation
    MISSING_REQUIRED_CITATION = "missing_required_citation"  # verdict or a blocker uncited
    WRONG_VERDICT = "wrong_verdict"  # names no verdict code, or the wrong one


def sentences(text: str) -> list[str]:
    return [s for s in SENTENCE_SPLIT_RE.split(text.strip()) if s]


class AuditSummary(Contract):
    text: NonEmptyText
    cited_ids: tuple[GraphNodeId, ...] = Field(min_length=1)
    generator: Slug = Field(description="'template' or 'llm:<model-id>'.")
    generator_version: Version
    fallback_reason: SummaryFallback | None = Field(
        default=None,
        description="Set when an LLM summary was rejected and the template was used instead.",
    )

    @model_validator(mode="after")
    def _well_formed(self) -> AuditSummary:
        inline = CITATION_RE.findall(self.text)
        if set(inline) != set(self.cited_ids):
            raise ValueError(
                "summary cited_ids must be exactly the inline citations: "
                f"inline {sorted(set(inline))}, listed {sorted(self.cited_ids)}"
            )
        if len(set(self.cited_ids)) != len(self.cited_ids):
            raise ValueError("summary lists a cited id twice")
        uncited = [s for s in sentences(self.text) if not CITATION_RE.search(s)]
        if uncited:
            raise ValueError(f"every summary sentence needs a citation; uncited: {uncited[0]!r}")
        if self.fallback_reason is not None and self.generator != "template":
            raise ValueError("only a template summary can record an LLM fallback")
        return self
