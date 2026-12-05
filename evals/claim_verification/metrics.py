"""Metrics for the claim-verification eval: confusion matrix, per-class P/R/F1, intervals.

Pure functions over (gold, predicted) label pairs, so they can be tested on toy data.
Undefined ratios (nothing predicted, nothing gold) are ``None``, never 0 or 1: a class
with no predictions has an *unknown* precision, not a perfect or a zero one.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class ClassScores:
    label: str
    support: int  # gold items of this class
    predicted: int  # items predicted as this class
    true_positives: int
    precision: float | None
    recall: float | None
    f1: float | None


def ratio(num: int, den: int) -> float | None:
    return num / den if den else None


def confusion(pairs: Iterable[tuple[str, str]], labels: Sequence[str]) -> dict[str, dict[str, int]]:
    """``matrix[gold][predicted]`` counts, with every label present on both axes."""
    counts = Counter(pairs)
    unknown = {x for pair in counts for x in pair} - set(labels)
    if unknown:
        raise ValueError(f"labels not in {list(labels)}: {sorted(unknown)}")
    return {g: {p: counts[(g, p)] for p in labels} for g in labels}


def class_scores(matrix: dict[str, dict[str, int]]) -> list[ClassScores]:
    labels = list(matrix)
    out = []
    for c in labels:
        tp = matrix[c][c]
        support = sum(matrix[c].values())
        predicted = sum(matrix[g][c] for g in labels)
        p, r = ratio(tp, predicted), ratio(tp, support)
        f1 = 2 * p * r / (p + r) if p is not None and r is not None and p + r > 0 else None
        if p == 0 and r == 0:
            f1 = 0.0
        out.append(ClassScores(c, support, predicted, tp, p, r, f1))
    return out


def accuracy(matrix: dict[str, dict[str, int]]) -> float | None:
    total = sum(sum(row.values()) for row in matrix.values())
    return ratio(sum(matrix[c][c] for c in matrix), total)


def macro_f1(scores: Sequence[ClassScores]) -> float | None:
    """Mean F1 over classes that have gold items; None if any of those F1s is undefined."""
    f1s = [s.f1 for s in scores if s.support]
    if not f1s or any(f is None for f in f1s):
        return None
    return sum(f1s) / len(f1s)  # type: ignore[arg-type]


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson score interval for a proportion; None when n == 0."""
    if n == 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def set_scores(gold: set[str], predicted: set[str]) -> tuple[int, int, int]:
    """(true positives, false positives, false negatives) of a predicted set."""
    return len(gold & predicted), len(predicted - gold), len(gold - predicted)
