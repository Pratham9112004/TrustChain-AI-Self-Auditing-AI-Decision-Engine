"""Mock service-selection agents that read their inputs from evidence, so they can be re-run.

Error attribution re-runs the agent on counterfactual evidence (an excerpt corrected, a
missing one supplied) through an ``AgentReplayer`` hook. These agents therefore take
their inputs only from the case file's evidence, the way a real agent reads its tool
outputs:

- the monthly budget from the requirements doc's "Monthly budget" line;
- the monthly cost and trust score from the vendor registry response;
- the contract value from the decision register row.

``Selector`` adopts the service if the cost share <= 43% and the trust score >= 620 (the
policy's limits). A planted bug (``score_bug_below_share``) makes a version skip the
trust check for low cost shares. ``SelectorAgents`` dispatches a re-run to the agent
version that made the proposal, and provides the bug-free version as the *reference*
agent (the synthetic world only).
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

BUDGET = re.compile(r"^Monthly budget:\s*([\d,.]+)", re.MULTILINE)
MAX_SHARE = 0.43
MIN_SCORE = 620


def _pointer(ev: Evidence) -> str | None:
    span = ev.provenance.span
    return span.pointer if isinstance(span, JsonPointerSpan) else None


@dataclass(frozen=True)
class Selector:
    agent_id: str = "mock-selector"
    version: str = "0.8.0"
    #: The planted bug: below this cost share the trust score is not checked.
    score_bug_below_share: float | None = None

    def adopts(self, share: float, score: float) -> bool:
        if self.score_bug_below_share is not None and share < self.score_bug_below_share:
            return share <= MAX_SHARE
        return share <= MAX_SHARE and score >= MIN_SCORE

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

        budget_ev = find("doc.requirements", text="Monthly budget")
        cost_ev = find("api.vendor_registry", pointer="/body/monthly_cost")
        score_ev = find("api.vendor_registry", pointer="/body/score")
        value_ev = find("db.decision_register", pointer="/contract_value")
        m = BUDGET.search(budget_ev.content) if budget_ev is not None else None
        pid = proposal_id or f"prop_{task.case_id.lower()}"
        if m is None or cost_ev is None or score_ev is None or value_ev is None:
            return DecisionProposal(
                id=pid,
                agent_id=self.agent_id,
                agent_version=self.version,
                task=task,
                proposed_decision=Decision.ESCALATE_TO_HUMAN,
                rationale=Rationale(text="The case file lacks an input the rules need."),
                submitted_at=submitted_at,
            )
        assert budget_ev is not None
        budget = float(m.group(1).replace(",", ""))
        cost = float(json.loads(cost_ev.content))
        score = json.loads(score_ev.content)
        share = round(cost / budget, 4)
        claims = (
            Claim(
                id="clm_budget",
                field="project.monthly_budget",
                value=budget,
                unit="USD",
                evidence_ids=(budget_ev.id,),
            ),
            Claim(
                id="clm_cost",
                field="service.monthly_cost",
                value=cost,
                unit="USD",
                evidence_ids=(cost_ev.id,),
            ),
            Claim(
                id="clm_share",
                field="service.cost_share",
                value=share,
                derived_from=("clm_cost", "clm_budget"),
                derivation="cost_share_v1",
            ),
            Claim(
                id="clm_trust",
                field="registry.trust_score",
                value=score,
                evidence_ids=(score_ev.id,),
            ),
            Claim(
                id="clm_contract",
                field="service.contract_value",
                value=float(json.loads(value_ev.content)),
                unit="USD",
                evidence_ids=(value_ev.id,),
            ),
        )
        return DecisionProposal(
            id=pid,
            agent_id=self.agent_id,
            agent_version=self.version,
            task=task,
            proposed_decision=Decision.APPROVE if self.adopts(share, score) else Decision.DENY,
            claims=claims,
            evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
            rationale=Rationale(
                text="Cost share and trust score against the 43% and 620 limits [clm_share].",
                cited_ids=("clm_share",),
            ),
            submitted_at=submitted_at,
        )


CORRECT = Selector()
BUGGY = Selector(version="0.8.1-score-bug", score_bug_below_share=0.25)


class SelectorAgents:
    """The agent replay hook (``AgentReplayer``) and the reference agent."""

    def __init__(
        self,
        agents: Mapping[str, Selector] | None = None,
        reference: Selector = CORRECT,
    ) -> None:
        self.agents = dict(agents or {a.version: a for a in (CORRECT, BUGGY)})
        self.reference = reference

    def _run(
        self, agent: Selector, trace: AuditTrace, evidence: Sequence[Evidence]
    ) -> DecisionProposal:
        p = trace.proposal
        return agent.propose(p.task, trace.sources, evidence, p.submitted_at, proposal_id=p.id)

    def rerun(self, trace: AuditTrace, evidence: tuple[Evidence, ...]) -> DecisionProposal:
        return self._run(self.agents[trace.proposal.agent_version], trace, evidence)

    def reference_proposal(
        self, trace: AuditTrace, evidence: tuple[Evidence, ...]
    ) -> DecisionProposal:
        return self._run(self.reference, trace, evidence)
