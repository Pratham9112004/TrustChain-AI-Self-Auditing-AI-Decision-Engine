"""Loan underwriting agents that read their inputs from evidence, so they can be re-run.

The Phase 8 attribution re-runs the agent on counterfactual evidence (an excerpt
corrected, a missing one supplied) through an ``AgentReplayer`` hook. These mock
underwriters therefore take their inputs only from the case file's evidence, the way a
real agent reads its tool outputs:

- monthly income from the paystub's "Gross pay" line;
- monthly debt and credit score from the credit bureau response;
- the loan amount from the application row.

``Underwriter`` approves if DTI <= 43% and score >= 620 (the policy's limits). A planted
bug (``score_bug_below_dti``) makes a version skip the score check for low debt ratios.
``LoanAgents`` dispatches a re-run to the agent version that made the proposal, and
provides the bug-free version as the *reference* agent (simulator only).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from core.contracts import (
    AuditTrace,
    Claim,
    Decision,
    DecisionProposal,
    Evidence,
    JsonPointerSpan,
    Rationale,
    Source,
    Task,
)

PAY = re.compile(r"^Gross pay \(monthly\):\s*([\d,.]+)", re.MULTILINE)
MAX_DTI = 0.43
MIN_SCORE = 620


def _pointer(ev: Evidence) -> str | None:
    span = ev.provenance.span
    return span.pointer if isinstance(span, JsonPointerSpan) else None


@dataclass(frozen=True)
class Underwriter:
    agent_id: str = "mock-underwriter"
    version: str = "0.8.0"
    #: The planted bug: below this debt ratio the credit score is not checked.
    score_bug_below_dti: float | None = None

    def approves(self, dti: float, score: float) -> bool:
        if self.score_bug_below_dti is not None and dti < self.score_bug_below_dti:
            return dti <= MAX_DTI
        return dti <= MAX_DTI and score >= MIN_SCORE

    def propose(
        self,
        task: Task,
        sources: Sequence[Source],
        evidence: Sequence[Evidence],
        submitted_at: datetime,
        proposal_id: str | None = None,
    ) -> DecisionProposal:
        types = {s.id: s.source_type for s in sources}

        def find(source_type: str, *, pointer: str | None = None, text: str | None = None):  # type: ignore[no-untyped-def]
            for ev in evidence:
                if types.get(ev.provenance.source_id) != source_type:
                    continue
                if pointer is not None and _pointer(ev) == pointer:
                    return ev
                if text is not None and text in ev.content:
                    return ev
            return None

        pay = find("paystub", text="Gross pay")
        debt_ev = find("api.credit_bureau", pointer="/body/monthly_obligations")
        score_ev = find("api.credit_bureau", pointer="/body/score")
        amount_ev = find("db.loan_applications", pointer="/loan_amount")
        m = PAY.search(pay.content) if pay is not None else None
        pid = proposal_id or f"prop_{task.case_id.lower()}"
        if m is None or debt_ev is None or score_ev is None or amount_ev is None:
            return DecisionProposal(
                id=pid,
                agent_id=self.agent_id,
                agent_version=self.version,
                task=task,
                proposed_decision=Decision.ESCALATE_TO_HUMAN,
                rationale=Rationale(text="The case file lacks an input the rules need."),
                submitted_at=submitted_at,
            )
        assert pay is not None
        income = float(m.group(1).replace(",", ""))
        debt = float(json.loads(debt_ev.content))
        score = json.loads(score_ev.content)
        dti = round(debt / income, 4)
        claims = (
            Claim(
                id="clm_income",
                field="applicant.monthly_income",
                value=income,
                unit="USD",
                evidence_ids=(pay.id,),
            ),
            Claim(
                id="clm_debt",
                field="applicant.monthly_debt",
                value=debt,
                unit="USD",
                evidence_ids=(debt_ev.id,),
            ),
            Claim(
                id="clm_dti",
                field="applicant.dti",
                value=dti,
                derived_from=("clm_debt", "clm_income"),
                derivation="dti_v1",
            ),
            Claim(
                id="clm_score",
                field="bureau.credit_score",
                value=score,
                evidence_ids=(score_ev.id,),
            ),
            Claim(
                id="clm_amount",
                field="loan.amount",
                value=float(json.loads(amount_ev.content)),
                unit="USD",
                evidence_ids=(amount_ev.id,),
            ),
        )
        return DecisionProposal(
            id=pid,
            agent_id=self.agent_id,
            agent_version=self.version,
            task=task,
            proposed_decision=Decision.APPROVE if self.approves(dti, score) else Decision.DENY,
            claims=claims,
            evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
            rationale=Rationale(
                text="DTI and credit score against the 43% and 620 limits [clm_dti].",
                cited_ids=("clm_dti",),
            ),
            submitted_at=submitted_at,
        )


CORRECT = Underwriter()
BUGGY = Underwriter(version="0.8.1-score-bug", score_bug_below_dti=0.25)


class LoanAgents:
    """The agent replay hook (``AgentReplayer``) and the reference agent."""

    def __init__(
        self,
        agents: Mapping[str, Underwriter] | None = None,
        reference: Underwriter = CORRECT,
    ) -> None:
        self.agents = dict(agents or {a.version: a for a in (CORRECT, BUGGY)})
        self.reference = reference

    def _run(self, agent: Underwriter, trace: AuditTrace, evidence: Sequence[Evidence]):  # type: ignore[no-untyped-def]
        p = trace.proposal
        return agent.propose(p.task, trace.sources, evidence, p.submitted_at, proposal_id=p.id)

    def rerun(self, trace: AuditTrace, evidence: tuple[Evidence, ...]) -> DecisionProposal:
        return self._run(self.agents[trace.proposal.agent_version], trace, evidence)

    def reference_proposal(
        self, trace: AuditTrace, evidence: tuple[Evidence, ...]
    ) -> DecisionProposal:
        return self._run(self.reference, trace, evidence)
