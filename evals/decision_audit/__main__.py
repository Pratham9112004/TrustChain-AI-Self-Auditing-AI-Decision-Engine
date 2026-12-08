"""``uv run python -m evals.decision_audit [--check]``: run the decision-audit eval and
(re)write ``evals/decision_audit/REPORT.md``; ``--check`` fails if it is stale."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from evals.decision_audit.dataset import CASES, load_cases
from evals.decision_audit.run import build_report

REPORT = Path(__file__).resolve().parent / "REPORT.md"
LABEL = "evals/decision_audit/cases"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.decision_audit")
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--report", type=Path, default=REPORT)
    parser.add_argument("--check", action="store_true", help="fail if the report is stale")
    args = parser.parse_args(argv)
    fresh = build_report(load_cases(args.cases), LABEL)
    if args.check:
        current = args.report.read_text(encoding="utf-8") if args.report.exists() else ""
        if current != fresh:
            print(f"{args.report} is stale: rerun `python -m evals.decision_audit`")
            return 1
        print(f"{args.report} is up to date")
        return 0
    args.report.write_text(fresh, encoding="utf-8", newline="\n")
    print(f"wrote {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
