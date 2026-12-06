"""Calibration math: from the uncalibrated confidence score to an observed frequency (ADR-039).

Everything is plain Python with fixed iteration rules and rounding, so a fit is a pure
function of its training points: a learning-ledger entry stores those points and is
re-fitted when it is loaded (ADR-040), and the same fit comes out on any machine.

**What is fitted.** Each training point is ``(raw, correct)``: the confidence score an
audit recorded (``ConfidenceBreakdown.overall``) and whether the proposed decision
turned out right. The calibrator estimates ``P(correct | raw)``.

**Which method** (``choose_method``):

- fewer than ``min_samples`` points, or fewer than ``min_per_class`` of either label:
  ``none``. Nothing is shown as a probability (principle 7);
- fewer than ``isotonic_min`` points: **Platt** scaling, ``sigmoid(a * logit(raw) + b)``.
  Two parameters, so it is stable on small windows, but it can only bend the score
  monotonically along one sigmoid;
- otherwise **isotonic** regression (pool-adjacent-violators): any monotone step shape,
  but it needs more data, or every step is noise.

**Shrinkage.** The fitted curve ``f`` is pulled toward the window's smoothed base rate
``(positives + 1) / (n + 2)``: ``p = w * f(raw) + (1 - w) * base`` with
``w = n / (n + shrinkage)``. A small window therefore stays close to "the average
outcome" instead of trusting a noisy curve; as ``n`` grows, ``w`` goes to 1. A mix of
a monotone curve and a constant is still monotone, so the ranking is preserved.

**Error measures.** ``ece`` (expected calibration error, equal-width bins) and
``brier``. With ``n`` points, ECE has a noise floor of roughly ``sqrt(bins / n)``
divided by a small constant even for a perfectly calibrated predictor, so differences
below a few hundredths on a 100-point block are not evidence of anything.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

#: Rounding of every fitted number, so fits compare exactly across platforms.
PRECISION = 6

#: Scores are clipped to [EPS, 1 - EPS] before the logit, so 0 and 1 stay finite.
EPS = 1e-3

#: Newton iterations for Platt scaling, and the convergence tolerance on the step.
PLATT_MAX_ITER = 100
PLATT_TOL = 1e-10
#: ...and on the gradient, per training point.
PLATT_GTOL = 1e-9
#: Small ridge on both Platt parameters: keeps the fit defined when every score is equal.
PLATT_RIDGE = 1e-6

#: Default number of equal-width bins for ECE and reliability diagrams.
ECE_BINS = 10


class CalibrationMethod(StrEnum):
    NONE = "none"  # not enough data: the score stays uncalibrated
    PLATT = "platt"
    ISOTONIC = "isotonic"


@dataclass(frozen=True)
class CalibrationSettings:
    """Guards and knobs; recorded in every fitted model so a refit can be checked."""

    window: int = 300  # most recent judged outcomes used for a fit
    min_samples: int = 30  # below this: no calibration at all
    min_per_class: int = 5  # need this many correct AND wrong outcomes
    isotonic_min: int = 150  # Platt below this, isotonic from here
    shrinkage: float = 20.0  # pseudo-count pulling the curve toward the base rate

    def __post_init__(self) -> None:
        if self.window < 1 or self.min_samples < 2 or self.min_per_class < 1:
            raise ValueError("window >= 1, min_samples >= 2 and min_per_class >= 1 required")
        if self.min_samples > self.window:
            raise ValueError("min_samples cannot exceed the window")
        if self.isotonic_min < self.min_samples:
            raise ValueError("isotonic_min cannot be below min_samples")
        if not (self.shrinkage >= 0 and math.isfinite(self.shrinkage)):
            raise ValueError("shrinkage must be a finite number >= 0")


def _r(x: float) -> float:
    return round(x, PRECISION) + 0.0  # + 0.0 turns -0.0 into 0.0


def logit(p: float) -> float:
    p = min(max(p, EPS), 1.0 - EPS)
    return math.log(p / (1.0 - p))


def sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def base_rate(labels: Sequence[bool]) -> float:
    """Laplace-smoothed share of correct outcomes: (positives + 1) / (n + 2)."""
    return _r((sum(labels) + 1) / (len(labels) + 2))


def choose_method(labels: Sequence[bool], settings: CalibrationSettings) -> tuple[str, str]:
    """(method, reason). The reason is recorded in the model."""
    n, pos = len(labels), sum(labels)
    neg = n - pos
    if n < settings.min_samples:
        return CalibrationMethod.NONE, f"{n} judged outcomes < minimum {settings.min_samples}"
    if min(pos, neg) < settings.min_per_class:
        return (
            CalibrationMethod.NONE,
            f"{pos} correct / {neg} wrong: need at least {settings.min_per_class} of each",
        )
    if n < settings.isotonic_min:
        return CalibrationMethod.PLATT, f"{n} outcomes < {settings.isotonic_min}: Platt scaling"
    return CalibrationMethod.ISOTONIC, f"{n} outcomes >= {settings.isotonic_min}: isotonic"


# ---------------------------------------------------------------------- Platt


def fit_platt(scores: Sequence[float], labels: Sequence[bool]) -> tuple[float, float]:
    """(a, b) of ``sigmoid(a * logit(score) + b)``, by damped Newton on the log loss.

    Targets are Platt's smoothed labels, ``(N+ + 1) / (N+ + 2)`` for a correct outcome
    and ``1 / (N- + 2)`` for a wrong one, so a perfectly separable window does not send
    the parameters to infinity.
    """
    if len(scores) != len(labels) or not scores:
        raise ValueError("fit_platt needs equally many scores and labels, at least one")
    pos = sum(labels)
    neg = len(labels) - pos
    hi, lo = (pos + 1) / (pos + 2), 1 / (neg + 2)
    xs = [logit(s) for s in scores]
    ts = [hi if y else lo for y in labels]

    def loss(a: float, b: float) -> float:
        total = PLATT_RIDGE * (a * a + b * b) / 2
        for x, t in zip(xs, ts, strict=True):
            z = a * x + b
            # log(1 + e^z) - t*z, written stably
            total += (z if z > 0 else 0.0) + math.log1p(math.exp(-abs(z))) - t * z
        return total

    a, b = 1.0, 0.0
    current = loss(a, b)
    for _ in range(PLATT_MAX_ITER):
        g_a = PLATT_RIDGE * a
        g_b = PLATT_RIDGE * b
        h_aa = h_bb = PLATT_RIDGE
        h_ab = 0.0
        for x, t in zip(xs, ts, strict=True):
            p = sigmoid(a * x + b)
            d = p - t
            w = p * (1 - p)
            g_a += d * x
            g_b += d
            h_aa += w * x * x
            h_ab += w * x
            h_bb += w
        if max(abs(g_a), abs(g_b)) < PLATT_GTOL * len(xs):
            break  # stationary: with all scores equal, only the ridge curves one direction
        det = h_aa * h_bb - h_ab * h_ab
        if det <= 0:
            break
        step_a = (h_bb * g_a - h_ab * g_b) / det
        step_b = (h_aa * g_b - h_ab * g_a) / det
        if abs(step_a) + abs(step_b) < PLATT_TOL:
            break
        size = 1.0
        while size > 1e-8:  # halve the step until the loss goes down
            na, nb = a - size * step_a, b - size * step_b
            new = loss(na, nb)
            if new <= current:
                a, b, current = na, nb, new
                break
            size /= 2
        else:
            break
    return _r(a), _r(b)


def platt_predict(a: float, b: float, score: float) -> float:
    return sigmoid(a * logit(score) + b)


# ---------------------------------------------------------------------- isotonic


def fit_isotonic(
    scores: Sequence[float], labels: Sequence[bool]
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Knots ``(xs, ys)`` of the non-decreasing least-squares fit (pool adjacent violators).

    Equal scores are pooled first, so each distinct score gets one fitted value; between
    knots the prediction is interpolated linearly, outside them it is held flat.
    """
    if len(scores) != len(labels) or not scores:
        raise ValueError("fit_isotonic needs equally many scores and labels, at least one")
    by_score: dict[float, list[float]] = {}
    for s, y in zip(scores, labels, strict=True):
        by_score.setdefault(s, []).append(1.0 if y else 0.0)
    # blocks: [sum of labels, count, first knot index, last knot index]
    xs = sorted(by_score)
    blocks: list[list[float]] = []
    for i, x in enumerate(xs):
        ys = by_score[x]
        blocks.append([sum(ys), float(len(ys)), i, i])
        while len(blocks) > 1 and (blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]):
            s2, n2, _, last = blocks.pop()
            blocks[-1][0] += s2
            blocks[-1][1] += n2
            blocks[-1][3] = last
    fitted = [0.0] * len(xs)
    for total, count, first, last in blocks:
        for i in range(int(first), int(last) + 1):
            fitted[i] = _r(total / count)
    return tuple(_r(x) for x in xs), tuple(fitted)


def isotonic_predict(xs: Sequence[float], ys: Sequence[float], score: float) -> float:
    if score <= xs[0]:
        return ys[0]
    if score >= xs[-1]:
        return ys[-1]
    lo, hi = 0, len(xs) - 1
    while hi - lo > 1:  # binary search for xs[lo] <= score < xs[hi]
        mid = (lo + hi) // 2
        if xs[mid] <= score:
            lo = mid
        else:
            hi = mid
    t = (score - xs[lo]) / (xs[hi] - xs[lo])
    return ys[lo] + t * (ys[hi] - ys[lo])


# ---------------------------------------------------------------------- error measures


def ece(probs: Sequence[float], labels: Sequence[bool], bins: int = ECE_BINS) -> float:
    """Expected calibration error: sum over equal-width bins of (share) * |accuracy - mean p|."""
    if len(probs) != len(labels):
        raise ValueError("ece needs equally many probabilities and labels")
    if not probs:
        return 0.0
    sums = [[0.0, 0.0, 0] for _ in range(bins)]  # sum p, sum y, count
    for p, y in zip(probs, labels, strict=True):
        b = min(int(p * bins), bins - 1)
        sums[b][0] += p
        sums[b][1] += 1.0 if y else 0.0
        sums[b][2] += 1
    n = len(probs)
    return _r(sum(abs(sy - sp) / n for sp, sy, c in sums if c))


def brier(probs: Sequence[float], labels: Sequence[bool]) -> float:
    if len(probs) != len(labels):
        raise ValueError("brier needs equally many probabilities and labels")
    if not probs:
        return 0.0
    return _r(
        sum((p - (1.0 if y else 0.0)) ** 2 for p, y in zip(probs, labels, strict=True)) / len(probs)
    )


def reliability_bins(
    probs: Sequence[float], labels: Sequence[bool], bins: int = ECE_BINS
) -> list[tuple[float, float, int]]:
    """Per non-empty bin: (mean predicted, observed share correct, count)."""
    sums = [[0.0, 0.0, 0] for _ in range(bins)]
    for p, y in zip(probs, labels, strict=True):
        b = min(int(p * bins), bins - 1)
        sums[b][0] += p
        sums[b][1] += 1.0 if y else 0.0
        sums[b][2] += 1
    return [(_r(sp / c), _r(sy / c), int(c)) for sp, sy, c in sums if c]
