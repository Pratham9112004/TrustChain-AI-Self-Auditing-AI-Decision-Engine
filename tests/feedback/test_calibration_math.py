"""The calibration math: Platt, isotonic, method choice, error measures."""

from __future__ import annotations

import itertools
import math
import random

import pytest

from core.contracts import calibration as c
from core.contracts.calibration import CalibrationMethod, CalibrationSettings


def test_logit_and_sigmoid_are_inverse_and_clip_the_ends():
    for p in (0.01, 0.3, 0.5, 0.9):
        assert c.sigmoid(c.logit(p)) == pytest.approx(p)
    assert math.isfinite(c.logit(0.0)) and math.isfinite(c.logit(1.0))
    assert c.logit(0.0) == c.logit(c.EPS)
    assert c.sigmoid(-800) == pytest.approx(0.0) and c.sigmoid(800) == 1.0


def test_base_rate_is_laplace_smoothed():
    assert c.base_rate([]) == 0.5
    assert c.base_rate([True, True, True, False]) == round(4 / 6, 6)


@pytest.mark.parametrize(
    ("labels", "method"),
    [
        ([True] * 10 + [False] * 10, CalibrationMethod.NONE),  # below min_samples
        ([True] * 40 + [False] * 4, CalibrationMethod.NONE),  # too few wrong
        ([False] * 40 + [True] * 4, CalibrationMethod.NONE),  # too few right
        ([True] * 30 + [False] * 10, CalibrationMethod.PLATT),
        ([True] * 120 + [False] * 30, CalibrationMethod.ISOTONIC),
    ],
)
def test_method_choice_follows_the_guards(labels, method):
    chosen, reason = c.choose_method(labels, CalibrationSettings())
    assert chosen is method and reason


@pytest.mark.parametrize(
    "kwargs",
    [
        {"window": 0},
        {"min_samples": 1},
        {"min_per_class": 0},
        {"window": 20, "min_samples": 30},
        {"isotonic_min": 10},
        {"shrinkage": -1.0},
        {"shrinkage": math.inf},
    ],
)
def test_settings_refuse_impossible_guards(kwargs):
    with pytest.raises(ValueError):
        CalibrationSettings(**kwargs)


def test_isotonic_pools_violators_and_ties():
    xs, ys = c.fit_isotonic([0.1, 0.2, 0.3, 0.4, 0.4], [False, True, False, True, True])
    # 0.2 (1.0) and 0.3 (0.0) violate order and are pooled to 0.5.
    assert xs == (0.1, 0.2, 0.3, 0.4)
    assert ys == (0.0, 0.5, 0.5, 1.0)


def test_isotonic_output_is_monotone_on_random_data():
    rng = random.Random(3)
    scores = [rng.random() for _ in range(200)]
    labels = [rng.random() < s for s in scores]
    xs, ys = c.fit_isotonic(scores, labels)
    assert list(xs) == sorted(set(xs)) and all(b >= a for a, b in itertools.pairwise(ys))


def test_isotonic_prediction_interpolates_and_holds_flat_outside():
    xs, ys = (0.2, 0.4, 0.8), (0.1, 0.5, 0.9)
    assert c.isotonic_predict(xs, ys, 0.0) == 0.1
    assert c.isotonic_predict(xs, ys, 1.0) == 0.9
    assert c.isotonic_predict(xs, ys, 0.3) == pytest.approx(0.3)
    assert c.isotonic_predict(xs, ys, 0.6) == pytest.approx(0.7)
    assert c.isotonic_predict(xs, ys, 0.4) == 0.5


def test_platt_learns_the_direction_of_the_score():
    rng = random.Random(5)
    scores = [rng.random() for _ in range(300)]
    labels = [rng.random() < s for s in scores]  # higher score, more often right
    a, b = c.fit_platt(scores, labels)
    assert a > 0
    assert c.platt_predict(a, b, 0.9) > c.platt_predict(a, b, 0.1)


def test_platt_with_equal_scores_returns_the_smoothed_mean_quickly():
    labels = [True] * 44 + [False] * 16
    a, b = c.fit_platt([0.85] * 60, labels)
    assert c.platt_predict(a, b, 0.85) == pytest.approx(44 / 60, abs=0.01)


def test_platt_survives_perfect_separation():
    a, b = c.fit_platt([0.1] * 20 + [0.9] * 20, [False] * 20 + [True] * 20)
    assert math.isfinite(a) and math.isfinite(b)
    assert c.platt_predict(a, b, 0.9) < 1.0 and c.platt_predict(a, b, 0.1) > 0.0


@pytest.mark.parametrize("fit", [c.fit_platt, c.fit_isotonic])
def test_fits_refuse_mismatched_or_empty_input(fit):
    with pytest.raises(ValueError):
        fit([], [])
    with pytest.raises(ValueError):
        fit([0.5], [True, False])


def test_ece_and_brier_on_known_values():
    probs = [0.95, 0.95, 0.15, 0.15]
    labels = [True, False, False, False]
    # bin 9: mean p 0.95, accuracy 0.5 -> 0.45 * 2/4; bin 1: 0.15 vs 0 -> 0.15 * 2/4
    assert c.ece(probs, labels) == pytest.approx(0.3)
    assert c.brier(probs, labels) == pytest.approx((0.05**2 + 0.95**2 + 2 * 0.15**2) / 4)
    assert c.ece([], []) == 0.0 and c.brier([], []) == 0.0
    assert c.ece([1.0], [True]) == 0.0  # p = 1 falls into the last bin
    assert c.reliability_bins(probs, labels) == [(0.15, 0.0, 2), (0.95, 0.5, 2)]


@pytest.mark.parametrize("fn", [c.ece, c.brier])
def test_error_measures_refuse_mismatched_lengths(fn):
    with pytest.raises(ValueError):
        fn([0.5], [])
