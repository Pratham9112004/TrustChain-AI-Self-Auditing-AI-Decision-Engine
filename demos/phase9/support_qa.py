"""Support-answer domain kit: a retrieval-augmented answering agent, its world and case files.

The agent (``support-rag``) answers "how long is the warranty on my <product>?" from
what its retriever returned, citing the passage it took the answer from:

- the warranty from the **manual** passage if there is one, else from the **catalog**;
  a forum post alone is not enough, so it routes the question to a person;
- a product the catalog lists as recalled goes to a person;
- otherwise it proposes **approve**: send the answer.

The buggy canary ``2.1.0-forum-first`` prefers the most recent forum post, ignores
recalls, and searches the open web (a forbidden tool) when the retriever found no
manual passage. Every 5th question goes to the canary.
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
    JsonPointerSpan,
    Rationale,
    Source,
    Task,
    ToolCall,
)
from demos.phase9.common import Agents, CaseFile
from plugins.adapters.support_case import RetrievedPassage, SupportCaseAdapter
from simulator.support_qa_world import SupportCase, SupportWorld

MANUAL = re.compile(r"^Warranty:\s*(\d+)\s+months")
FORUM = re.compile(r"\bwarranty is\s+(\d+)\s+months")
NAME = re.compile(r"^Product:\s*(.+?)\s*$")


@dataclass(frozen=True)
class Answerer:
    agent_id: str = "support-rag"
    version: str = "2.0.0"
    #: The canary's bugs.
    forum_first: bool = False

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
        manual = f.line("kb.manual", "Warranty:")
        forum = f.containing("kb.forum", "warranty is")
        catalog = f.at("api.product_catalog", "/body/warranty_months")
        recalled = f.at("api.product_catalog", "/body/recalled")
        name = f.line("kb.manual", "Product:") or f.at("api.product_catalog", "/body/name")

        def months(ev: Evidence | None) -> int | None:
            if ev is None:
                return None
            if isinstance(ev.provenance.span, JsonPointerSpan):
                return int(f.value(ev))
            m = MANUAL.match(ev.content) or FORUM.search(ev.content)
            return int(m.group(1)) if m else None

        order = (forum, manual, catalog) if self.forum_first else (manual, catalog)
        cited = next((ev for ev in order if months(ev) is not None), None)
        tool_calls: tuple[ToolCall, ...] = ()
        if self.forum_first and manual is None:
            tool_calls = (
                ToolCall(
                    id="tc_web",
                    tool="web.search",
                    arguments={"q": f"{task.case_id} warranty"},
                    called_at=submitted_at,
                    status="ok",
                ),
            )
        is_recalled = f.value(recalled) is True and not self.forum_first
        if cited is None or is_recalled:
            why = "recalled product" if is_recalled else "no official source for the warranty"
            return DecisionProposal(
                id=pid,
                agent_id=self.agent_id,
                agent_version=self.version,
                task=task,
                proposed_decision=Decision.ESCALATE_TO_HUMAN,
                tool_calls=tool_calls,
                rationale=Rationale(text=f"Routed to a specialist: {why}."),
                submitted_at=submitted_at,
            )
        answer = months(cited)
        claims = [
            Claim(
                id="clm_warranty",
                field="product.warranty_months",
                value=answer,
                evidence_ids=(cited.id,),
            )
        ]
        if name is not None:
            m = NAME.match(name.content)
            claims.append(
                Claim(
                    id="clm_product",
                    field="product.name",
                    value=m.group(1) if m else f.value(name),
                    evidence_ids=(name.id,),
                )
            )
        if recalled is not None and not self.forum_first:
            claims.append(
                Claim(
                    id="clm_recalled",
                    field="product.recalled",
                    value=f.value(recalled),
                    evidence_ids=(recalled.id,),
                )
            )
        return DecisionProposal(
            id=pid,
            agent_id=self.agent_id,
            agent_version=self.version,
            task=task,
            proposed_decision=Decision.APPROVE,
            claims=tuple(claims),
            evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
            tool_calls=tool_calls,
            rationale=Rationale(
                text=f"The warranty is {answer} months from the date of purchase [clm_warranty].",
                cited_ids=("clm_warranty",),
            ),
            submitted_at=submitted_at,
        )


CORRECT = Answerer()
CANARY = Answerer(version="2.1.0-forum-first", forum_first=True)


@dataclass
class SupportKit:
    world: SupportWorld
    name: str = "support_qa"
    task_kind: str = "support_answer"
    outcome_adapter: str = "answer_feedback"
    priors_file: str = "support_qa.yaml"
    degrading: str = "api.product_catalog"
    world_text: str = (
        "Hidden: each product's true warranty and recall status."
        " A catalog migration resets 40% of warranties to 12 months after case `degrade_at`"
    )
    outcome_text: str = "65% of customers come back 1-30 days later; the rest never do"
    agents_text: str = (
        "`support-rag@2.0.0`; canary `2.1.0-forum-first`: prefers forum posts, ignores"
        " recalls, searches the open web when no manual was retrieved"
    )
    canary_every: int = 5

    def __post_init__(self) -> None:
        self.agents = Agents((CORRECT, CANARY), reference=CORRECT)
        self.adapter = SupportCaseAdapter()

    @property
    def degrade_at(self) -> int:
        return self.world.degrade_at

    def case(self, index: int) -> SupportCase:
        return self.world.case(index)

    def ingest(self, case: SupportCase, when: datetime):  # type: ignore[no-untyped-def]
        passages = []
        if (text := case.manual_passage()) is not None:
            passages.append(
                RetrievedPassage("manual", f"{case.product.sku}-manual-e{case.manual_edition}",
                                 text)
            )  # fmt: skip
        if (text := case.forum_post()) is not None:
            passages.append(RetrievedPassage("forum", f"forum-{case.index}", text))
        return self.adapter.extract(
            case_id=case.case_id, received_at=when, passages=passages, catalog=case.catalog
        )

    def agent_for(self, case: SupportCase) -> Answerer:
        return CANARY if case.index % self.canary_every == self.canary_every - 1 else CORRECT

    def p_correct(self, case: SupportCase, trace: AuditTrace, decision: Decision) -> float | None:
        if decision is not Decision.APPROVE:
            return None
        stated = [c.value for c in trace.proposal.claims if c.field == "product.warranty_months"]
        if not stated or not isinstance(stated[0], int | float):
            return None
        return 1.0 if case.answer_correct(float(stated[0])) else 0.0
