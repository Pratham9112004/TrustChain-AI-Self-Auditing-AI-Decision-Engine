"""Stage ``review``: the independent reviewer's advisory concerns (ADR-055).

It runs after the deterministic checks (so the reviewer sees their results) and before
confidence and the verdict. It only adds findings; it cannot change or remove anything an
earlier stage found, and the verdict rules turn its findings into caution only:
high -> ``REVIEW_CONCERN`` blocker (escalate), medium -> ``REVIEW_CONCERN`` warning,
low -> recorded. Without a reviewer the stage is not in the pipeline at all.
"""

from __future__ import annotations

from collections import Counter
from typing import ClassVar

from core.contracts import IdPrefix, ReviewFinding, StepKind, make_id
from core.engine.context import AuditContext
from core.engine.stage import StageOutput
from core.review import LLMReviewer, build_dossier


class ReviewStage:
    name: ClassVar[str] = "independent_review"
    version: ClassVar[str] = "1.0.0"
    step_kind: ClassVar[StepKind | None] = StepKind.REVIEW
    writes: ClassVar[frozenset[str]] = frozenset({"review_findings"})

    def __init__(self, reviewer: LLMReviewer) -> None:
        self.reviewer = reviewer

    @property
    def component_tag(self) -> str:
        return self.reviewer.component_tag

    def run(self, ctx: AuditContext) -> StageOutput:
        dossier, allowed = build_dossier(ctx)
        answer = self.reviewer.review(dossier, allowed, proposal_id=ctx.proposal.id)
        findings = tuple(
            ReviewFinding(
                id=make_id(IdPrefix.REVIEW_FINDING, ctx.proposal_hash, i, f.text),
                severity=f.severity,
                category=f.category,
                text=f.text,
                cited_ids=f.cited_ids,
            )
            for i, f in enumerate(answer.findings, start=1)
        )
        if answer.failure is not None:
            summary = f"Independent review produced nothing: {answer.failure}."
        else:
            counts = Counter(f.severity.value for f in findings)
            summary = (
                f"Independent review ({self.reviewer.component_tag}) raised {len(findings)} "
                "concern(s)"
                + (
                    ": " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
                    if counts
                    else ""
                )
                + "."
            )
            if answer.dropped:
                summary += (
                    f" {len(answer.dropped)} finding(s) failed validation and were dropped: "
                    + "; ".join(answer.dropped)
                )
        return StageOutput(
            summary=summary[:4000],
            updates={"review_findings": findings},
            inputs=tuple(
                dict.fromkeys((ctx.proposal.id, *(c for f in findings for c in f.cited_ids)))
            ),
        )
