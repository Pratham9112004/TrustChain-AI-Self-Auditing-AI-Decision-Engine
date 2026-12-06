"""Plain-language summaries of finished audits, with validated citations (ADR-034).

- ``TemplateSummarizer``: deterministic, always valid; the default.
- ``LLMSummarizer``: asks a model (through ``CachedLLM`` for replay) for a summary that
  cites node IDs; any answer that fails validation is discarded and the template is
  used instead, with the reason recorded.

Summaries explain; they never decide. They are written after the verdict, from the
assembled trace, and nothing reads them back into the audit.
"""

from __future__ import annotations

from core.explain.llm import SUMMARY_PROMPT_VERSION, LLMSummarizer, audit_digest
from core.explain.template import Summarizer, TemplateSummarizer

__all__ = [
    "SUMMARY_PROMPT_VERSION",
    "LLMSummarizer",
    "Summarizer",
    "TemplateSummarizer",
    "audit_digest",
]
