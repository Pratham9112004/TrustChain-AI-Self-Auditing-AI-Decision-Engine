"""Correction: what the agent should change, computed from one finding (ADR-056).

A blocked or escalated decision is only useful to an agent if it says what to fix. Each
correction answers exactly one blocker or warning of the verdict, names it (``finding``
code + ``subject`` node), and says what to do. Corrections are computed by code from the
finished trace, so they can be recomputed and checked like everything else; an LLM may
reword the instruction, but a reworded correction must still answer a real finding, or
the rewording is dropped.

Severity follows the verdict rules:

- ``must_fix``: a blocker that BLOCKs. The decision cannot go ahead as proposed.
- ``should_fix``: a blocker that escalates. A person decides unless it is fixed.
- ``consider``: a warning. The decision may go ahead (after a person approves it, since
  only a clean ALLOW is approved automatically).
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from core.contracts.common import Contract, NonEmptyText, Slug
from core.contracts.ids import CorrectionId


class CorrectionSeverity(StrEnum):
    MUST_FIX = "must_fix"
    SHOULD_FIX = "should_fix"
    CONSIDER = "consider"


class Correction(Contract):
    id: CorrectionId
    severity: CorrectionSeverity
    finding: Slug = Field(description="The blocker or warning code it answers.")
    subject: str | None = Field(
        description="The finding's subject (a node of the trace, or the unresolved ID the "
        "agent cited); None only for low confidence."
    )
    instruction: NonEmptyText = Field(description="What to do, addressed to the agent.")
    detail: NonEmptyText | None = Field(
        default=None, description="The auditor's finding behind it, verbatim."
    )
    wording: Slug = Field(
        default="template", description="'template', or 'llm:<provider>:<model>' if reworded."
    )
