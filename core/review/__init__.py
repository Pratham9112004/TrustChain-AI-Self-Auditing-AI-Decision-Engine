"""The independent reviewer: advisory concerns about a proposal (ADR-055).

- ``LLMReviewer``: asks an LLM (any ``LLMProvider``, wrapped in ``CachedLLM``) to review
  the proposal against the evidence the auditor resolved. Its answer is parsed and every
  finding is validated by code; the reviewer never decides.
- ``build_dossier``: what the reviewer reads, assembled by the auditor from the audit
  so far, and the IDs a finding may cite.

The audit step that runs it is ``core.engine.stages.review.ReviewStage``: it mints the
``rv_`` findings that survive validation; high-severity ones escalate, medium ones warn,
low ones are recorded only. Like the other logic packages, this one never imports the
engine.
"""

from __future__ import annotations

from core.review.llm import (
    PROMPT_VERSION,
    LLMReviewer,
    ProposedFinding,
    ReviewAnswer,
    build_dossier,
    check_finding,
)

__all__ = [
    "PROMPT_VERSION",
    "LLMReviewer",
    "ProposedFinding",
    "ReviewAnswer",
    "build_dossier",
    "check_finding",
]
