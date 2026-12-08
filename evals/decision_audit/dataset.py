"""The labelled cases (``cases/*.json``): a small project, a submission, a gold verdict.

Each file has a ``base`` submission and ``cases`` that override it field by field;
``cases/_project.json`` holds the project files every case starts from, and a case may
add or replace files. The gold verdict is what the auditor *should* rule under the
built-in decision pack's intent, written with a one-line reason. Cases the auditor is
known to get wrong are labelled with the right answer anyway (category ``known_limit``),
so the report shows them as misses instead of hiding them.

The labels were written by the project's developer alongside the rules, so the eval
measures conformance to the intended policy, not accuracy on decisions in the wild.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from trustchain.submission import Submission

CASES = Path(__file__).resolve().parent / "cases"
VERDICTS = ("allow", "allow_with_warnings", "escalate_to_human", "block")


@dataclass(frozen=True)
class Case:
    id: str
    group: str
    category: str
    gold: str
    why: str
    files: dict[str, str]
    submission: Submission


def load_cases(directory: Path = CASES) -> list[Case]:
    project = json.loads((directory / "_project.json").read_text(encoding="utf-8"))
    cases: list[Case] = []
    seen: set[str] = set()
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith("_"):
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        base: dict[str, Any] = data["base"]
        for raw in data["cases"]:
            if raw["id"] in seen:
                raise ValueError(f"{path.name}: case {raw['id']} is listed twice")
            if raw["gold"] not in VERDICTS:
                raise ValueError(f"{path.name}: case {raw['id']}: unknown gold {raw['gold']!r}")
            seen.add(raw["id"])
            cases.append(
                Case(
                    id=raw["id"],
                    group=path.stem,
                    category=raw["category"],
                    gold=raw["gold"],
                    why=raw["why"],
                    files={**project, **raw.get("files", {})},
                    submission=Submission.model_validate({**base, **raw["submission"]}),
                )
            )
    return cases
