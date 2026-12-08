"""The auditor's quantitative assessment: an optional risk forecast and its confidence."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from core.contracts.common import Contract, FieldPath, NonEmptyText, Probability, Slug, Version
from core.contracts.ids import ClaimId, GraphNodeId, PredictionId


class Prediction(Contract):
    """The auditor's own forecast of the case outcome. ``Outcome`` is compared against it."""

    id: PredictionId
    target: FieldPath = Field(description="What is predicted, e.g. 'service.rollback_90d'.")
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


class CalibrationStatus(StrEnum):
    #: A heuristic score in [0, 1]. It ranks proposals but is NOT a probability.
    UNCALIBRATED = "uncalibrated"
    #: Mapped onto observed outcome frequencies by the named calibration model.
    CALIBRATED = "calibrated"


class ConfidenceBreakdown(Contract):
    """How sure the auditor is that the *proposed* decision is correct, and why.

    ``overall`` is the quantity that gets calibrated against outcomes: "of proposals the
    auditor scored 0.8, about 80% turned out correct". Until that has been done it is a
    score, not a probability, and ``calibration`` says so (principle 7). ``method``
    names the aggregation formula and every component is recorded, so the trace
    recomputes the overall value (ADR-029).
    """

    overall: Probability = Field(
        description="Confidence in [0, 1]. A probability only when calibration is 'calibrated'."
    )
    method: Slug = Field(description="Aggregation method + version, e.g. 'evidence_product_v1'.")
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
    calibration: CalibrationStatus = Field(
        default=CalibrationStatus.UNCALIBRATED,
        description="Whether `overall` has been calibrated against outcomes.",
    )
    calibration_model: Version | None = Field(
        default=None, description="Calibration model id@version; set exactly when calibrated."
    )

    @property
    def is_probability(self) -> bool:
        """Only a calibrated overall may be read or shown as a probability."""
        return self.calibration is CalibrationStatus.CALIBRATED

    @property
    def below_threshold(self) -> bool:
        return self.overall < self.escalation_threshold

    @model_validator(mode="after")
    def _unique_components(self) -> ConfidenceBreakdown:
        names = [c.name for c in self.components]
        if len(set(names)) != len(names):
            raise ValueError("confidence: duplicate component names")
        if self.is_probability != (self.calibration_model is not None):
            raise ValueError("confidence: a calibration model is named exactly when calibrated")
        return self
