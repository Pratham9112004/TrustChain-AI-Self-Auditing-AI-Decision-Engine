"""The auditor's quantitative assessment: an optional risk forecast and its confidence."""

from __future__ import annotations

from pydantic import Field, model_validator

from core.contracts.common import Contract, FieldPath, NonEmptyText, Probability, Slug, Version
from core.contracts.ids import ClaimId, GraphNodeId, PredictionId


class Prediction(Contract):
    """The auditor's own forecast of the case outcome. ``Outcome`` is compared against it."""

    id: PredictionId
    target: FieldPath = Field(description="What is predicted, e.g. 'loan.default_12m'.")
    probability: Probability
    model_name: Slug
    model_version: Version
    input_claim_ids: tuple[ClaimId, ...] = Field(
        min_length=1,
        description="Observations or SUPPORTED agent claims only (checked by the trace).",
    )


class ConfidenceComponent(Contract):
    name: Slug
    value: Probability
    weight: float = Field(ge=0.0)
    explanation: NonEmptyText
    refs: tuple[GraphNodeId, ...] = Field(
        default=(), description="Graph nodes that drove this component."
    )


class ConfidenceBreakdown(Contract):
    """How likely the auditor thinks the *proposed* decision is correct, and why.

    ``overall`` is the quantity that gets calibrated against outcomes: "of proposals the
    auditor scored 0.8, about 80% turned out correct". The contract does not fix the
    aggregation formula. ``method`` names it and every component is recorded, so the
    overall value can be recomputed and audited.
    """

    overall: Probability
    method: Slug = Field(description="Aggregation method + version, e.g. 'weighted_mean_v1'.")
    components: tuple[ConfidenceComponent, ...] = Field(min_length=1)
    escalation_threshold: Probability = Field(
        description="Below this the verdict cannot be APPROVE (LOW_CONFIDENCE blocker)."
    )
    source_reliability: dict[Slug, Probability] = Field(
        default_factory=dict,
        description="Learned reliability per source_type, as used for this decision.",
    )
    agent_reliability: Probability | None = Field(
        default=None, description="Learned track record of the proposing agent, if any."
    )

    @property
    def below_threshold(self) -> bool:
        return self.overall < self.escalation_threshold

    @model_validator(mode="after")
    def _unique_components(self) -> ConfidenceBreakdown:
        names = [c.name for c in self.components]
        if len(set(names)) != len(names):
            raise ValueError("confidence: duplicate component names")
        return self
