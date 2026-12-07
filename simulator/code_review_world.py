"""A synthetic code-review world: pull requests with hidden defects and delayed incidents.

Each case is a pull request an AI reviewer must approve (merge) or deny (request
changes). The hidden truth: whether the change is **bad**, i.e. carries a defect or a
leaked secret. Defect risk rises with the size of the change and with schema
migrations, and falls with test coverage. A defect is caught by the test suite with a
probability that rises with coverage (the true failing-test count is what a clean
re-run of the suite shows).

Four sources report on the change:

- **code host API**: lines added and deleted, files, whether it touches migrations;
  a system of record, always right;
- **CI** (test run tool output): the failing-test count and coverage. Before
  ``degrade_at`` it is wrong only through flaky tests (4% of clean runs show one
  failure); **from ``degrade_at``**, a broken runner image makes 35% of runs wrong: a red
  run (1 to 3 failures a clean re-run does not reproduce) for a change whose tests pass,
  a green one for a change whose tests fail;
- **static analysis** (tool output): high-severity findings (30% of defects flagged, 3%
  false positives) and leaked secrets (95% caught);
- **PR description** written by the author: "Tests: N failing", usually written before
  the last push, so it says 0 in 85% of PRs whatever the truth.

The outcome (was the change bad; the clean re-run's failing-test count; whether a
secret leaked) is revealed by an incident within 1 to 14 days, or by the end of the
observation window (14 to 21 days) when nothing happened. ``p_bad`` is the probability
the change is bad given every true fact a perfect investigation establishes (the clean
re-run, secrets, size, migrations, coverage): a defect no test catches stays noise.

Nothing on the auditor side may import this module. Case ``i`` comes from its own
``random.Random(f"{seed}:{index}")``.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import timedelta

P_SECRET = 0.025


def p_defect(lines: int, migrations: bool, coverage: float) -> float:
    """Prior defect risk of a change (logistic)."""
    z = -4.0 + 0.45 * math.log1p(lines) + 1.0 * migrations - 2.5 * (coverage - 0.75)
    return 1.0 / (1.0 + math.exp(-z))


def p_caught(coverage: float) -> float:
    """P(the test suite catches a defect)."""
    return 0.35 + 0.5 * coverage


@dataclass(frozen=True)
class ChangeTruth:
    lines_added: int
    lines_deleted: int
    files_changed: int
    migrations: bool
    coverage: float
    defective: bool
    secret: bool
    tests_failed: int  # what a clean re-run of the suite shows

    @property
    def lines_changed(self) -> int:
        return self.lines_added + self.lines_deleted

    @property
    def bad(self) -> bool:
        return self.defective or self.secret


@dataclass(frozen=True)
class ChangeReports:
    ci_failed: int
    scan_high: int
    scan_secrets: bool
    description_failed: int


@dataclass(frozen=True)
class ChangeCase:
    index: int
    case_id: str
    truth: ChangeTruth
    reports: ChangeReports
    p_bad: float
    ci_degraded: bool
    reveal_after: timedelta

    def revealed_facts(self) -> dict[str, float | int | bool | str]:
        return {
            "ci.tests_failed": self.truth.tests_failed,
            "scan.secrets_found": self.truth.secret,
        }

    def outcome_payload(self) -> dict[str, object]:
        """The ``change_outcome`` outcome adapter's payload."""
        return {"bad_change": self.truth.bad, "revealed_facts": self.revealed_facts()}

    def p_correct(self, decision: str) -> float | None:
        if decision == "approve":
            return 1.0 - self.p_bad
        if decision == "deny":
            return self.p_bad
        return None

    # the raw records

    def code_host_body(self) -> dict[str, object]:
        t = self.truth
        return {
            "number": self.index,
            "lines_added": t.lines_added,
            "lines_deleted": t.lines_deleted,
            "files_changed": t.files_changed,
            "touches_migrations": t.migrations,
        }

    def ci_output(self) -> dict[str, object]:
        return {
            "suite": "unit+integration",
            "failed": self.reports.ci_failed,
            "coverage": self.truth.coverage,
        }

    def scan_output(self) -> dict[str, object]:
        return {"high": self.reports.scan_high, "secrets": self.reports.scan_secrets}

    def description(self) -> str:
        return (
            f"PR #{self.index}: update service code\n"
            f"Tests: {self.reports.description_failed} failing\n"
            "Risk: low\n"
        )


def p_bad(t: ChangeTruth) -> float:
    if t.secret or t.tests_failed > 0:
        return 1.0
    p = p_defect(t.lines_changed, t.migrations, t.coverage)
    miss = p * (1 - p_caught(t.coverage))
    return miss / (miss + (1 - p))


@dataclass(frozen=True)
class CodeReviewWorld:
    seed: int = 13
    degrade_at: int = 150
    flaky: float = 0.04
    broken_runner_degraded: float = 0.35
    description_says_zero: float = 0.85

    def case(self, index: int) -> ChangeCase:
        rng = random.Random(f"{self.seed}:{index}")
        added = int(min(1500, max(1, math.exp(rng.gauss(4.0, 1.1)))))
        deleted = int(added * rng.uniform(0.0, 0.6))
        files = max(1, (added + deleted) // 40 + rng.randint(0, 3))
        migrations = rng.random() < 0.10
        coverage = round(rng.uniform(0.55, 0.98), 2)
        defective = rng.random() < p_defect(added + deleted, migrations, coverage)
        secret = rng.random() < P_SECRET
        caught = defective and rng.random() < p_caught(coverage)
        failed = rng.randint(1, 5) if caught else 0
        truth = ChangeTruth(added, deleted, files, migrations, coverage, defective, secret, failed)

        degraded = index >= self.degrade_at
        ci = failed
        if degraded and rng.random() < self.broken_runner_degraded:
            ci = 0 if failed else rng.randint(1, 3)
        elif failed == 0 and rng.random() < self.flaky:
            ci = 1
        high = rng.randint(1, 2) if defective and rng.random() < 0.3 else 0
        if not high and rng.random() < 0.03:
            high = 1
        scan_secret = secret and rng.random() < 0.95
        described = 0 if rng.random() < self.description_says_zero else failed
        reports = ChangeReports(ci, high, scan_secret, described)
        reveal = rng.randint(1, 14) if truth.bad else rng.randint(14, 21)
        return ChangeCase(
            index=index,
            case_id=f"PR-{30000 + index}",
            truth=truth,
            reports=reports,
            p_bad=p_bad(truth),
            ci_degraded=degraded,
            reveal_after=timedelta(days=reveal),
        )
