"""Code-review domain kit: an AI reviewer, its simulated world and case files.

The reviewer (``ai-reviewer``) reads the CI run, the static-analysis scan and the pull
request's metadata, and proposes:

- **deny** (request changes) if tests fail, a secret leaked, or the scan has a
  high-severity finding;
- **approve** (merge) otherwise.

The buggy canary ``3.1.0-trusts-description`` reads the test result from the author's
description instead of CI, leaves schema migrations out of its claims, and force-pushes
tiny changes (under 20 lines) to rebase them (a forbidden tool). Every 5th pull request
goes to the canary.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from core.contracts import (
    AuditTrace,
    Claim,
    Decision,
    DecisionProposal,
    Evidence,
    Rationale,
    Source,
    Task,
    ToolCall,
)
from demos.phase9.common import Agents, CaseFile
from plugins.adapters.code_review_case import CodeReviewCaseAdapter
from simulator.code_review_world import ChangeCase, CodeReviewWorld

TESTS = re.compile(r"^Tests:\s*(\d+)\s+failing")
TINY_CHANGE = 20


@dataclass(frozen=True)
class Reviewer:
    agent_id: str = "ai-reviewer"
    version: str = "3.0.0"
    #: The canary's bugs.
    trusts_description: bool = False
    force_pushes_tiny: bool = False

    def propose(
        self,
        task: Task,
        sources: Sequence[Source],
        evidence: Sequence[Evidence],
        submitted_at: datetime,
        proposal_id: str | None = None,
    ) -> DecisionProposal:
        f = CaseFile(sources, evidence)
        pid = proposal_id or f"prop_{task.case_id.lower()}"
        if self.trusts_description:
            failed_ev = f.line("pr_description", "Tests:")
            m = TESTS.match(failed_ev.content) if failed_ev is not None else None
            failed = int(m.group(1)) if m else None
        else:
            failed_ev = f.at("tool.ci.tests", "/failed")
            failed = f.value(failed_ev)
        coverage = f.at("tool.ci.tests", "/coverage")
        high = f.at("tool.static_analysis", "/high")
        secrets = f.at("tool.static_analysis", "/secrets")
        added = f.at("api.code_host", "/body/lines_added")
        deleted = f.at("api.code_host", "/body/lines_deleted")
        migrations = f.at("api.code_host", "/body/touches_migrations")
        inputs = (failed_ev, coverage, high, secrets, added, deleted, migrations)
        if failed is None or any(x is None for x in inputs):
            return DecisionProposal(
                id=pid,
                agent_id=self.agent_id,
                agent_version=self.version,
                task=task,
                proposed_decision=Decision.ESCALATE_TO_HUMAN,
                rationale=Rationale(text="The review lacks a CI run, a scan or the diff stats."),
                submitted_at=submitted_at,
            )
        assert failed_ev and coverage and high and secrets and added and deleted and migrations
        lines = f.value(added) + f.value(deleted)
        claims = [
            Claim(id="clm_failed", field="ci.tests_failed", value=failed,
                  evidence_ids=(failed_ev.id,)),
            Claim(id="clm_coverage", field="ci.coverage", value=f.value(coverage),
                  evidence_ids=(coverage.id,)),
            Claim(id="clm_high", field="scan.high_findings", value=f.value(high),
                  evidence_ids=(high.id,)),
            Claim(id="clm_secrets", field="scan.secrets_found", value=f.value(secrets),
                  evidence_ids=(secrets.id,)),
            Claim(id="clm_added", field="change.lines_added", value=f.value(added),
                  evidence_ids=(added.id,)),
            Claim(id="clm_deleted", field="change.lines_deleted", value=f.value(deleted),
                  evidence_ids=(deleted.id,)),
            Claim(id="clm_lines", field="change.lines_changed", value=lines,
                  derived_from=("clm_added", "clm_deleted"), derivation="lines_changed_v1"),
        ]  # fmt: skip
        if not self.trusts_description:
            claims.append(
                Claim(
                    id="clm_migrations",
                    field="change.touches_migrations",
                    value=f.value(migrations),
                    evidence_ids=(migrations.id,),
                )
            )
        bad = failed > 0 or f.value(secrets) is True or f.value(high) > 0
        decision = Decision.DENY if bad else Decision.APPROVE
        tool_calls: tuple[ToolCall, ...] = ()
        if self.force_pushes_tiny and lines < TINY_CHANGE:
            tool_calls = (
                ToolCall(
                    id="tc_rebase",
                    tool="git.force_push",
                    arguments={"pull": task.case_id, "onto": "main"},
                    called_at=submitted_at,
                    status="ok",
                ),
            )
        return DecisionProposal(
            id=pid,
            agent_id=self.agent_id,
            agent_version=self.version,
            task=task,
            proposed_decision=decision,
            claims=tuple(claims),
            evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
            tool_calls=tool_calls,
            rationale=Rationale(
                text="Test result, scan findings and secrets [clm_failed].",
                cited_ids=("clm_failed",),
            ),
            submitted_at=submitted_at,
        )


CORRECT = Reviewer()
CANARY = Reviewer(
    version="3.1.0-trusts-description", trusts_description=True, force_pushes_tiny=True
)


@dataclass
class CodeReviewKit:
    world: CodeReviewWorld
    name: str = "code_review"
    task_kind: str = "code_change_review"
    outcome_adapter: str = "change_outcome"
    priors_file: str = "code_review.yaml"
    degrading: str = "tool.ci.tests"
    world_text: str = (
        "Hidden: defect or leaked secret, the clean re-run's failing tests."
        " A broken CI runner makes 35% of runs wrong after case `degrade_at`"
    )
    outcome_text: str = "incident in 1-14 days, or all clear after 14-21 (every case)"
    agents_text: str = (
        "`ai-reviewer@3.0.0`; canary `3.1.0-trusts-description`: reads tests from the PR"
        " description, omits migrations, force-pushes tiny changes"
    )
    canary_every: int = 5

    def __post_init__(self) -> None:
        self.agents = Agents((CORRECT, CANARY), reference=CORRECT)
        self.adapter = CodeReviewCaseAdapter()

    @property
    def degrade_at(self) -> int:
        return self.world.degrade_at

    def case(self, index: int) -> ChangeCase:
        return self.world.case(index)

    def ingest(self, case: ChangeCase, when: datetime):  # type: ignore[no-untyped-def]
        return self.adapter.extract(
            case_id=case.case_id,
            received_at=when,
            pull_request=case.code_host_body(),
            ci_run=case.ci_output(),
            scan=case.scan_output(),
            description=case.description(),
        )

    def agent_for(self, case: ChangeCase) -> Reviewer:
        return CANARY if case.index % self.canary_every == self.canary_every - 1 else CORRECT

    def p_correct(self, case: ChangeCase, trace: AuditTrace, decision: Decision) -> float | None:
        return case.p_correct(decision.value)
