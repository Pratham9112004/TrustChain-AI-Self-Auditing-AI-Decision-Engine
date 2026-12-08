"""ReviewFinding: a concern raised by the independent reviewer (ADR-055).

The deterministic checks verify what code can verify: quotes, values, rules. They can't
tell that a decision ignores a requirement it never cites, or that a named risk has no
mitigation. An independent reviewer (an LLM that did not make the decision) reads the
proposal and the evidence and raises concerns.

The reviewer is advisory. Its findings never approve anything and never clear a blocker;
they can only add caution, by severity:

- ``high``: the decision is likely wrong or unsafe as proposed; a person decides
  (``REVIEW_CONCERN`` blocker, escalate);
- ``medium``: a gap a person should see (``REVIEW_CONCERN`` warning);
- ``low``: recorded in the audit, no effect on the verdict.

Every finding must cite nodes of the trace (evidence, claims, verifications, rules...)
that exist; the stage drops findings that don't, and the trace re-checks it.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from core.contracts.common import Contract, NonEmptyText
from core.contracts.ids import GraphNodeId, IdPrefix, ReviewFindingId, kind_of


class ReviewSeverity(StrEnum):
    HIGH = "high"  # escalates
    MEDIUM = "medium"  # warns
    LOW = "low"  # recorded only


class ReviewCategory(StrEnum):
    UNCONSIDERED_RISK = "unconsidered_risk"
    MISSING_ALTERNATIVE = "missing_alternative"
    REQUIREMENT_MISMATCH = "requirement_mismatch"
    UNSUPPORTED_REASONING = "unsupported_reasoning"
    OTHER = "other"


#: Node kinds a review finding may not cite: they don't exist yet when the review runs
#: (the verdict, steps) or are other findings of the same review.
UNCITABLE_BY_REVIEW = frozenset(
    {IdPrefix.VERDICT, IdPrefix.STEP, IdPrefix.REVIEW_FINDING, IdPrefix.PREDICTION}
)


class ReviewFinding(Contract):
    id: ReviewFindingId
    severity: ReviewSeverity
    category: ReviewCategory
    text: NonEmptyText = Field(description="The concern, in a sentence or two.")
    cited_ids: tuple[GraphNodeId, ...] = Field(
        min_length=1, description="Nodes of the trace the concern rests on; all must exist."
    )

    @model_validator(mode="after")
    def _citations(self) -> ReviewFinding:
        if len(set(self.cited_ids)) != len(self.cited_ids):
            raise ValueError(f"review finding {self.id}: cites an id twice")
        bad = [c for c in self.cited_ids if kind_of(c) in UNCITABLE_BY_REVIEW]
        if bad:
            raise ValueError(f"review finding {self.id}: cannot cite {bad}")
        return self
