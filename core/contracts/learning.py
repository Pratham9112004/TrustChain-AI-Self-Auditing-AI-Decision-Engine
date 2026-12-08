"""Outcome feedback and learning: what was learned from what (ADR-037, ADR-040).

- ``OutcomeReport``: what a caller reports about an audit: the trace it is about,
  which outcome adapter reads it, and the adapter's domain payload.
- ``FeedbackRecord``: the auditor's reading of one outcome: was the proposed decision
  right, what did the audit predict (the raw score, and the calibrated probability of
  the model fitted *before* this outcome arrived), and which source statements the
  revealed facts confirmed or refuted.
- ``LedgerEntry``: one learning update, with its state before and after and the
  outcomes that triggered it. A source-reliability update and a calibration refit are
  both **recomputed on load** from what the entry records (the checks; the training
  points), so the ledger cannot claim an update its own inputs do not produce.
"""

from __future__ import annotations

import math
from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime, Field, model_validator

from core.contracts.calibration import (
    PRECISION,
    CalibrationMethod,
    CalibrationSettings,
    base_rate,
    choose_method,
    ece,
    fit_isotonic,
    fit_platt,
    isotonic_predict,
    platt_predict,
)
from core.contracts.common import (
    Contract,
    Decision,
    FieldPath,
    NonEmptyText,
    Probability,
    ScalarValue,
    Slug,
    Version,
)
from core.contracts.feedback import Outcome
from core.contracts.hashing import canonical_json, sha256_hex
from core.contracts.ids import (
    FeedbackId,
    LearningUpdateId,
    ObservationId,
    OutcomeId,
    SourceId,
    TraceId,
)
from core.contracts.reliability import BetaPrior
from core.contracts.verdict import VerdictCode

#: How far a stored learned number may differ from its recomputation.
TOLERANCE = 1e-6


def _r(x: float) -> float:
    return round(x, PRECISION) + 0.0


# ---------------------------------------------------------------------- inputs


class OutcomeReport(Contract):
    """An outcome in the reporter's own terms, read by a named outcome adapter."""

    trace_id: TraceId
    adapter: Slug = Field(description="Outcome adapter that reads the payload.")
    payload: dict[str, Any] = Field(description="Domain-specific; the adapter validates it.")
    observed_at: AwareDatetime
    reported_by: Slug


class SourceCheck(Contract):
    """One source statement compared with a fact the outcome revealed."""

    observation_id: ObservationId = Field(description="The auditor's reading of the source.")
    source_id: SourceId
    source_type: Slug
    field: FieldPath
    stated: ScalarValue = Field(description="What the source said (the observation's value).")
    actual: ScalarValue = Field(description="What the outcome revealed.")
    correct: bool
    explanation: NonEmptyText


# ---------------------------------------------------------------------- reliability


class BetaState(Contract):
    """A source type's reliability: the hand-set prior plus discounted outcome counts.

    The posterior is ``Beta(prior.alpha + correct, prior.beta + wrong)``. The counts are
    kept apart from the prior, so the prior is never counted twice.
    """

    prior: BetaPrior
    correct: float = Field(ge=0, description="Discounted count of confirmed statements.")
    wrong: float = Field(ge=0, description="Discounted count of refuted statements.")
    checks: int = Field(ge=0, description="Undiscounted number of checks seen so far.")

    @property
    def posterior(self) -> BetaPrior:
        return BetaPrior(
            alpha=_r(self.prior.alpha + self.correct), beta=_r(self.prior.beta + self.wrong)
        )

    @property
    def mean(self) -> float:
        return self.posterior.mean

    def updated(self, checks: tuple[SourceCheck, ...], discount: float) -> BetaState:
        """Each check, in order: old counts times ``discount``, then +1 correct or wrong."""
        c, w = self.correct, self.wrong
        for check in checks:
            c, w = c * discount, w * discount
            if check.correct:
                c += 1.0
            else:
                w += 1.0
        return BetaState(
            prior=self.prior, correct=_r(c), wrong=_r(w), checks=self.checks + len(checks)
        )


class ReliabilityUpdate(Contract):
    source_type: Slug
    discount: float = Field(gt=0, le=1, description="Forgetting factor per check.")
    before: BetaState
    after: BetaState
    checks: tuple[SourceCheck, ...] = Field(min_length=1)
    registry_before: Version
    registry_after: Version

    @model_validator(mode="after")
    def _recomputes(self) -> ReliabilityUpdate:
        if any(c.source_type != self.source_type for c in self.checks):
            raise ValueError("reliability update: every check must be of its source type")
        if self.after.prior != self.before.prior:
            raise ValueError("reliability update: the prior cannot change in an update")
        want = self.before.updated(self.checks, self.discount)
        if (
            abs(want.correct - self.after.correct) > TOLERANCE
            or abs(want.wrong - self.after.wrong) > TOLERANCE
            or want.checks != self.after.checks
        ):
            raise ValueError(
                f"reliability update for {self.source_type}: after is "
                f"({self.after.correct}, {self.after.wrong}, {self.after.checks}), "
                f"its checks give ({want.correct}, {want.wrong}, {want.checks})"
            )
        return self


# ---------------------------------------------------------------------- calibration


class CalibrationPoint(Contract):
    outcome_id: OutcomeId
    raw: Probability = Field(description="Confidence score the audit recorded.")
    correct: bool = Field(description="Whether the proposed decision turned out right.")


class CalibrationModel(Contract):
    """A fitted map from the raw confidence score to P(proposed decision correct)."""

    method: CalibrationMethod
    reason: NonEmptyText
    n: int = Field(ge=0, description="Judged outcomes in the training window.")
    positives: int = Field(ge=0)
    window: int = Field(ge=1)
    min_samples: int = Field(ge=2)
    min_per_class: int = Field(ge=1)
    isotonic_min: int = Field(ge=2)
    shrinkage: float = Field(ge=0)
    base_rate: Probability
    platt_a: float | None = None
    platt_b: float | None = None
    iso_x: tuple[Probability, ...] = ()
    iso_y: tuple[Probability, ...] = ()

    @model_validator(mode="after")
    def _shape(self) -> CalibrationModel:
        if self.positives > self.n:
            raise ValueError("calibration model: more positives than outcomes")
        platt = self.platt_a is not None or self.platt_b is not None
        iso = bool(self.iso_x or self.iso_y)
        if platt != (self.method is CalibrationMethod.PLATT) or (
            platt and (self.platt_a is None or self.platt_b is None)
        ):
            raise ValueError("calibration model: Platt parameters exactly for method platt")
        if iso != (self.method is CalibrationMethod.ISOTONIC):
            raise ValueError("calibration model: isotonic knots exactly for method isotonic")
        if iso:
            if len(self.iso_x) != len(self.iso_y):
                raise ValueError("calibration model: isotonic knots need equal x and y")
            if any(b <= a for a, b in zip(self.iso_x, self.iso_x[1:], strict=False)) or any(
                b < a for a, b in zip(self.iso_y, self.iso_y[1:], strict=False)
            ):
                raise ValueError("calibration model: isotonic knots must be increasing")
        for v in (self.platt_a, self.platt_b, self.shrinkage):
            if v is not None and not math.isfinite(v):
                raise ValueError("calibration model: parameters must be finite")
        return self

    @property
    def settings(self) -> CalibrationSettings:
        return CalibrationSettings(
            window=self.window,
            min_samples=self.min_samples,
            min_per_class=self.min_per_class,
            isotonic_min=self.isotonic_min,
            shrinkage=self.shrinkage,
        )

    @property
    def version(self) -> str:
        """``calibration@<12 hex>`` of the whole model."""
        return f"calibration@{sha256_hex(canonical_json(self.model_dump(mode='json')))[:12]}"

    @property
    def active(self) -> bool:
        return self.method is not CalibrationMethod.NONE

    def predict(self, raw: float) -> float | None:
        """P(correct) for a raw score, or None when the model is not active."""
        if self.method is CalibrationMethod.PLATT:
            assert self.platt_a is not None and self.platt_b is not None
            f = platt_predict(self.platt_a, self.platt_b, raw)
        elif self.method is CalibrationMethod.ISOTONIC:
            f = isotonic_predict(self.iso_x, self.iso_y, raw)
        else:
            return None
        w = self.n / (self.n + self.shrinkage) if self.n + self.shrinkage > 0 else 1.0
        return _r(min(1.0, max(0.0, w * f + (1 - w) * self.base_rate)))


def fit_calibration(
    points: tuple[CalibrationPoint, ...], settings: CalibrationSettings
) -> CalibrationModel:
    """Fit a model on ``points`` (already cut to the window) under ``settings``."""
    if len(points) > settings.window:
        raise ValueError(f"{len(points)} points exceed the window {settings.window}")
    scores = [p.raw for p in points]
    labels = [p.correct for p in points]
    method, reason = choose_method(labels, settings)
    extra: dict[str, Any] = {}
    if method is CalibrationMethod.PLATT:
        extra["platt_a"], extra["platt_b"] = fit_platt(scores, labels)
    elif method is CalibrationMethod.ISOTONIC:
        extra["iso_x"], extra["iso_y"] = fit_isotonic(scores, labels)
    return CalibrationModel(
        method=method,
        reason=reason,
        n=len(points),
        positives=sum(labels),
        window=settings.window,
        min_samples=settings.min_samples,
        min_per_class=settings.min_per_class,
        isotonic_min=settings.isotonic_min,
        shrinkage=settings.shrinkage,
        base_rate=base_rate(labels),
        **extra,
    )


class CalibrationUpdate(Contract):
    before: CalibrationModel | None
    after: CalibrationModel
    training: tuple[CalibrationPoint, ...] = Field(description="The window the model was fit on.")
    ece_raw: float = Field(ge=0, description="ECE of the raw scores on the window.")
    ece_before: float | None = Field(
        default=None, ge=0, description="ECE of the previous model on the window, if active."
    )
    ece_after: float | None = Field(
        default=None, ge=0, description="ECE of the new model on the window (in-sample), if active."
    )

    @model_validator(mode="after")
    def _recomputes(self) -> CalibrationUpdate:
        refit = fit_calibration(self.training, self.after.settings)
        if refit != self.after:
            raise ValueError("calibration update: the model is not what its training window gives")
        labels = [p.correct for p in self.training]
        want = (
            ece([p.raw for p in self.training], labels),
            _window_ece(self.before, self.training),
            _window_ece(self.after, self.training),
        )
        got = (self.ece_raw, self.ece_before, self.ece_after)
        if any(
            (w is None) != (g is None)
            or (w is not None and g is not None and abs(w - g) > TOLERANCE)
            for w, g in zip(want, got, strict=True)
        ):
            raise ValueError(f"calibration update: ECE values {got}, recomputed {want}")
        return self


def _window_ece(
    model: CalibrationModel | None, points: tuple[CalibrationPoint, ...]
) -> float | None:
    if model is None or not model.active or not points:
        return None
    probs = [model.predict(p.raw) for p in points]
    return ece([p for p in probs if p is not None], [p.correct for p in points])


def calibration_update(
    before: CalibrationModel | None,
    training: tuple[CalibrationPoint, ...],
    settings: CalibrationSettings,
) -> CalibrationUpdate:
    after = fit_calibration(training, settings)
    return CalibrationUpdate(
        before=before,
        after=after,
        training=training,
        ece_raw=ece([p.raw for p in training], [p.correct for p in training]),
        ece_before=_window_ece(before, training),
        ece_after=_window_ece(after, training),
    )


# ---------------------------------------------------------------------- records


class FeedbackRecord(Contract):
    """The auditor's reading of one outcome, linked to the audit it is about."""

    id: FeedbackId
    outcome_id: OutcomeId
    trace_id: TraceId
    adapter: Version = Field(description="Outcome adapter name@version.")
    proposed_decision: Decision
    verdict: VerdictCode
    proposal_correct: bool | None = Field(
        description="Was the proposed decision right? None: the adapter cannot judge it."
    )
    raw_confidence: Probability = Field(description="The audit's (uncalibrated) score.")
    calibrated_confidence: Probability | None = Field(
        default=None,
        description=(
            "P(correct) from the calibration model current *before* this outcome arrived "
            "(a prequential forecast: the model never saw this outcome)."
        ),
    )
    calibration_model: Version | None = None
    source_checks: tuple[SourceCheck, ...] = ()
    recorded_at: AwareDatetime

    @model_validator(mode="after")
    def _calibrated_named(self) -> FeedbackRecord:
        if (self.calibrated_confidence is None) != (self.calibration_model is None):
            raise ValueError("feedback: a calibrated confidence names its model, and only then")
        return self


class LedgerKind(StrEnum):
    SOURCE_RELIABILITY = "source_reliability"
    CALIBRATION = "calibration"


class LedgerEntry(Contract):
    """One learning update: before, after, and the outcomes that triggered it."""

    id: LearningUpdateId
    seq: int = Field(ge=1)
    kind: LedgerKind
    subject: Slug = Field(description="The source type, or 'confidence' for calibration.")
    triggered_by: tuple[OutcomeId, ...] = Field(min_length=1)
    created_at: AwareDatetime
    reliability: ReliabilityUpdate | None = None
    calibration: CalibrationUpdate | None = None

    @model_validator(mode="after")
    def _one_payload(self) -> LedgerEntry:
        if self.kind is LedgerKind.SOURCE_RELIABILITY:
            if self.reliability is None or self.calibration is not None:
                raise ValueError("a source_reliability entry carries exactly a reliability update")
            if self.subject != self.reliability.source_type:
                raise ValueError("a source_reliability entry's subject is its source type")
        else:
            if self.calibration is None or self.reliability is not None:
                raise ValueError("a calibration entry carries exactly a calibration update")
            if self.subject != CALIBRATION_SUBJECT:
                raise ValueError(f"a calibration entry's subject is {CALIBRATION_SUBJECT!r}")
        return self


CALIBRATION_SUBJECT = "confidence"


class CalibratedConfidence(Contract):
    """The raw confidence score mapped through the current calibration model.

    Advisory: the verdict's gate still uses the raw score (the trace recomputes it).
    """

    raw: Probability
    probability: Probability
    model: Version
    method: CalibrationMethod
    n_outcomes: int = Field(ge=0, description="Judged outcomes the model was fit on.")


class FeedbackResult(Contract):
    """The result of recording an outcome: the stored outcome, its reading and what was
    learned."""

    outcome: Outcome
    record: FeedbackRecord
    ledger: tuple[LedgerEntry, ...] = ()
    source_priors: Version = Field(description="Reliability registry version after learning.")
    calibration_model: Version | None = Field(
        default=None, description="Current calibration model, if one is active."
    )
