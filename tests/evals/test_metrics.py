"""The eval's metric functions, on toy data with hand-computed answers."""

from __future__ import annotations

import pytest

from evals.claim_verification.metrics import (
    accuracy,
    class_scores,
    confusion,
    macro_f1,
    ratio,
    set_scores,
    wilson,
)

L = ("a", "b", "c")


def test_confusion_counts_every_cell():
    m = confusion([("a", "a"), ("a", "b"), ("b", "b"), ("c", "a")], L)
    assert m == {
        "a": {"a": 1, "b": 1, "c": 0},
        "b": {"a": 0, "b": 1, "c": 0},
        "c": {"a": 1, "b": 0, "c": 0},
    }


def test_confusion_rejects_unknown_labels():
    with pytest.raises(ValueError, match="labels not in"):
        confusion([("a", "z")], L)


def test_class_scores_hand_computed():
    # gold a: 3 (2 right, 1 -> b); gold b: 1 (right); predicted a: 2+1 (one c predicted a)
    m = confusion([("a", "a"), ("a", "a"), ("a", "b"), ("b", "b"), ("c", "a")], L)
    a, b, c = class_scores(m)
    assert (a.support, a.predicted, a.true_positives) == (3, 3, 2)
    assert a.precision == pytest.approx(2 / 3) and a.recall == pytest.approx(2 / 3)
    assert a.f1 == pytest.approx(2 / 3)
    assert (b.precision, b.recall) == (0.5, 1.0) and b.f1 == pytest.approx(2 / 3)
    assert (c.precision, c.recall, c.f1) == (None, 0.0, None)  # never predicted: unknown
    assert accuracy(m) == pytest.approx(3 / 5)
    assert macro_f1([a, b, c]) is None  # an undefined F1 makes the mean undefined


def test_zero_precision_and_recall_give_zero_f1():
    m = confusion([("a", "b"), ("b", "a")], L)
    a, b, c = class_scores(m)
    assert (a.precision, a.recall, a.f1) == (0.0, 0.0, 0.0)
    assert c.support == 0 and c.recall is None
    assert macro_f1([a, b, c]) == 0.0  # classes with no gold items are left out


def test_perfect_scores_and_empty_input():
    m = confusion([("a", "a"), ("b", "b")], L)
    assert accuracy(m) == 1.0
    assert macro_f1(class_scores(m)) == 1.0
    assert accuracy(confusion([], L)) is None
    assert macro_f1(class_scores(confusion([], L))) is None
    assert ratio(1, 0) is None


def test_wilson_interval():
    lo, hi = wilson(55, 65)
    # centre (p + z^2/2n) / (1 + z^2/n) = 0.8268, half-width 0.0874
    assert lo == pytest.approx(0.7395, abs=1e-4) and hi == pytest.approx(0.9142, abs=1e-4)
    assert wilson(0, 0) is None
    assert wilson(0, 5)[0] == 0.0 and wilson(5, 5)[1] == 1.0


def test_set_scores():
    assert set_scores({"x", "y"}, {"y", "z"}) == (1, 1, 1)
