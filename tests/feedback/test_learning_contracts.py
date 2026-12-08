"""Learning contracts: Beta updates and calibration refits are recomputed on load."""

from __future__ import annotations

import itertools
import random

import pytest
from pydantic import ValidationError

from core.contracts import (
    BetaPrior,
    BetaState,
    CalibratedConfidence,
    CalibrationModel,
    CalibrationPoint,
    FeedbackRecord,
    LedgerEntry,
    LedgerKind,
    ReliabilityUpdate,
    SourceCheck,
    calibration_update,
    fit_calibration,
)
from core.contracts.calibration import CalibrationMethod, CalibrationSettings
from tests.feedback.builders import T

PRIOR = BetaPrior(alpha=8, beta=2)
EMPTY = BetaState(prior=PRIOR, correct=0.0, wrong=0.0, checks=0)
SMALL = CalibrationSettings(window=60, min_samples=10, min_per_class=2, isotonic_min=40)


def check(correct: bool, source_type: str = "doc.requirements", n: int = 0) -> SourceCheck:
    return SourceCheck(
        observation_id=f"obs_{n}",
        source_id=f"src_{n}",
        source_type=source_type,
        field="project.monthly_budget",
        stated=5200.0,
        actual=5200.0 if correct else 6000.0,
        correct=correct,
        explanation="compared",
    )


def points(n: int, seed: int = 1) -> tuple[CalibrationPoint, ...]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        raw = round(rng.random(), 3)
        out.append(CalibrationPoint(outcome_id=f"out_{i}", raw=raw, correct=rng.random() < raw))
    return tuple(out)


# ---------------------------------------------------------------- Beta reliability


def test_beta_state_adds_discounted_counts_to_the_prior():
    st = EMPTY.updated((check(True), check(False), check(True)), discount=0.5)
    # correct: ((0*.5+1)*.5)*.5+1 = 1.25; wrong: ((0*.5)*.5+1)*.5 = 0.5
    assert (st.correct, st.wrong, st.checks) == (1.25, 0.5, 3)
    assert st.posterior == BetaPrior(alpha=9.25, beta=2.5)
    assert st.mean == pytest.approx(9.25 / 11.75)
    assert EMPTY.mean == PRIOR.mean


def test_without_discount_the_counts_are_plain_tallies():
    st = EMPTY.updated(tuple(check(i % 4 != 0, n=i) for i in range(20)), discount=1.0)
    assert (st.correct, st.wrong) == (15.0, 5.0)


def test_discounting_lets_a_degrading_source_fall_faster():
    good = EMPTY.updated(tuple(check(True, n=i) for i in range(200)), discount=1.0)
    bad = tuple(check(False, n=i) for i in range(30))
    kept = good.updated(bad, discount=1.0).mean
    forgot = EMPTY.updated(tuple(check(True, n=i) for i in range(200)), 0.95).updated(bad, 0.95)
    assert forgot.mean < kept - 0.2


def _update(**changes) -> dict:
    after = EMPTY.updated((check(True),), 0.98)
    base = {
        "source_type": "doc.requirements",
        "discount": 0.98,
        "before": EMPTY,
        "after": after,
        "checks": (check(True),),
        "registry_before": "priors@a",
        "registry_after": "priors@b",
    }
    return {**base, **changes}


def test_a_reliability_update_recomputes_from_its_checks():
    ReliabilityUpdate(**_update())
    forged = BetaState(prior=PRIOR, correct=5.0, wrong=0.0, checks=1)
    with pytest.raises(ValidationError, match="its checks give"):
        ReliabilityUpdate(**_update(after=forged))
    with pytest.raises(ValidationError, match="its source type"):
        ReliabilityUpdate(**_update(checks=(check(True, "api.vendor_registry"),)))
    moved = BetaState(prior=BetaPrior(alpha=1, beta=1), correct=1.0, wrong=0.0, checks=1)
    with pytest.raises(ValidationError, match="prior cannot change"):
        ReliabilityUpdate(**_update(after=moved))


# ---------------------------------------------------------------- calibration model


def test_fit_picks_none_then_platt_then_isotonic():
    assert fit_calibration(points(5), SMALL).method is CalibrationMethod.NONE
    assert fit_calibration(points(20), SMALL).method is CalibrationMethod.PLATT
    assert fit_calibration(points(60), SMALL).method is CalibrationMethod.ISOTONIC
    with pytest.raises(ValueError, match="exceed the window"):
        fit_calibration(points(61), SMALL)


def test_an_inactive_model_predicts_nothing():
    model = fit_calibration(points(5), SMALL)
    assert not model.active and model.predict(0.7) is None


@pytest.mark.parametrize("n", [20, 60])
def test_predictions_are_monotone_probabilities_and_shrunk(n):
    model = fit_calibration(points(n), SMALL)
    preds = [model.predict(x / 20) for x in range(21)]
    assert all(p is not None and 0 <= p <= 1 for p in preds)
    assert all(b >= a for a, b in itertools.pairwise(preds))
    # with shrinkage nothing reaches the extremes on a small window
    assert preds[0] > 0 and preds[-1] < 1


def test_shrinkage_zero_trusts_the_curve_and_large_shrinkage_gives_the_base_rate():
    pts = points(60)
    raw_curve = fit_calibration(
        pts, CalibrationSettings(window=60, min_samples=10, min_per_class=2, isotonic_min=40,
                                 shrinkage=0.0)
    )  # fmt: skip
    flat = fit_calibration(
        pts, CalibrationSettings(window=60, min_samples=10, min_per_class=2, isotonic_min=40,
                                 shrinkage=1e9)
    )  # fmt: skip
    assert raw_curve.predict(0.0) == raw_curve.iso_y[0]
    assert flat.predict(0.0) == pytest.approx(flat.base_rate, abs=1e-6)
    assert flat.predict(1.0) == pytest.approx(flat.base_rate, abs=1e-6)


def test_model_version_changes_with_the_fit():
    a, b = fit_calibration(points(20, 1), SMALL), fit_calibration(points(20, 2), SMALL)
    assert a.version.startswith("calibration@") and a.version != b.version
    assert a.settings == SMALL


def _model(**changes) -> dict:
    base = fit_calibration(points(20), SMALL).model_dump()
    return {**base, **changes}


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"positives": 99}, "more positives"),
        ({"platt_a": None}, "Platt parameters"),
        ({"iso_x": (0.1,), "iso_y": (0.2,)}, "isotonic knots exactly"),
        ({"platt_a": float("nan")}, "finite"),
    ],
)
def test_model_shape_is_checked(changes, match):
    with pytest.raises(ValidationError, match=match):
        CalibrationModel(**_model(**changes))


def test_isotonic_knots_must_be_paired_and_increasing():
    iso = fit_calibration(points(60), SMALL).model_dump()
    with pytest.raises(ValidationError, match="equal x and y"):
        CalibrationModel(**{**iso, "iso_y": iso["iso_y"][:-1]})
    with pytest.raises(ValidationError, match="increasing"):
        CalibrationModel(**{**iso, "iso_x": tuple(reversed(iso["iso_x"]))})


def test_a_calibration_update_is_refit_on_load():
    before = fit_calibration(points(20), SMALL)
    upd = calibration_update(before, points(40), SMALL)
    assert upd.ece_before is not None and upd.ece_after is not None
    assert type(upd).model_validate_json(upd.model_dump_json()) == upd
    forged = upd.model_dump()
    forged["after"]["base_rate"] = 0.99
    with pytest.raises(ValidationError, match="not what its training window gives"):
        type(upd).model_validate(forged)
    forged = {**upd.model_dump(), "ece_after": 0.0}
    with pytest.raises(ValidationError, match="ECE values"):
        type(upd).model_validate(forged)
    forged = {**upd.model_dump(), "ece_before": None}
    with pytest.raises(ValidationError, match="ECE values"):
        type(upd).model_validate(forged)


def test_a_first_inactive_fit_has_no_model_ece():
    upd = calibration_update(None, points(5), SMALL)
    assert upd.ece_before is None and upd.ece_after is None and upd.ece_raw >= 0


# ---------------------------------------------------------------- records and entries


def record(**changes) -> dict:
    base = {
        "id": "fb_1",
        "outcome_id": "out_1",
        "trace_id": "trc_1",
        "adapter": "revealed_decision@1.0.0",
        "proposed_decision": "approve",
        "verdict": "allow",
        "proposal_correct": True,
        "raw_confidence": 0.8,
        "recorded_at": T,
    }
    return {**base, **changes}


def test_a_calibrated_confidence_names_its_model():
    FeedbackRecord(**record(calibrated_confidence=0.7, calibration_model="calibration@x"))
    with pytest.raises(ValidationError, match="names its model"):
        FeedbackRecord(**record(calibrated_confidence=0.7))
    with pytest.raises(ValidationError, match="names its model"):
        FeedbackRecord(**record(calibration_model="calibration@x"))


def test_ledger_entries_carry_exactly_their_payload():
    rel = ReliabilityUpdate(**_update())
    cal = calibration_update(None, points(20), SMALL)
    common = {"id": "lu_1", "seq": 1, "triggered_by": ("out_1",), "created_at": T}
    LedgerEntry(
        **common, kind=LedgerKind.SOURCE_RELIABILITY, subject="doc.requirements", reliability=rel
    )
    LedgerEntry(**common, kind=LedgerKind.CALIBRATION, subject="confidence", calibration=cal)
    bad = [
        {"kind": LedgerKind.SOURCE_RELIABILITY, "subject": "doc.requirements"},
        {"kind": LedgerKind.SOURCE_RELIABILITY, "subject": "other", "reliability": rel},
        {"kind": LedgerKind.CALIBRATION, "subject": "confidence", "reliability": rel},
        {"kind": LedgerKind.CALIBRATION, "subject": "doc.requirements", "calibration": cal},
    ]
    for b in bad:
        with pytest.raises(ValidationError):
            LedgerEntry(**common, **b)
    with pytest.raises(ValidationError):
        LedgerEntry(**{**common, "triggered_by": ()}, kind="calibration", subject="confidence",
                    calibration=cal)  # fmt: skip


def test_calibrated_confidence_is_bounded():
    with pytest.raises(ValidationError):
        CalibratedConfidence(raw=0.5, probability=1.2, model="m", method="platt", n_outcomes=3)
