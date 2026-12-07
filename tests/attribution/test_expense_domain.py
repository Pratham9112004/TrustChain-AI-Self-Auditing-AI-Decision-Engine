"""Attribution in a second domain (expense claims): only packs and settings change.

A receipt understates an expense that is over the 2,000 EUR limit; the agent approves on
it, the auditor allows it, and a later review reveals the true amount. Production mode
must blame the receipt (BAD_EVIDENCE), with no expense-specific code anywhere in core.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest

from core.attribution import AttributionEngine, AttributionRegistry, ProductionReference
from core.contracts import (
    Claim,
    Concern,
    DecisionProposal,
    ErrorCategory,
    OutcomeReport,
    Rationale,
    Task,
)
from core.engine import InMemoryEvidenceStore, default_pipeline
from core.evidence.reliability import SourceRegistry
from core.feedback import LearningLoop
from core.graph import GraphRepository
from core.policy.pack import PolicyRegistry
from core.storage import Database
from core.verification.pack import PackRegistry
from demos.phase8_attribution import PLUGINS
from plugins.adapters import DbRowAdapter, TextDocumentAdapter
from plugins.outcomes import default_outcome_adapters

T = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)
CASE = "EXP-2026-0099"
RECEIPT = "Merchant: Example Hotel Berlin\nDate: 2026-11-02\nTotal: {amount:.2f} EUR\n"


@contextmanager
def scenario(receipt_amount: float, claimed: float, truth: float, correct: str):
    """One expense audit and its revealed outcome; yields (trace, production engine)."""
    with Database() as db:
        clock = {"t": T}
        repo = GraphRepository(db, clock=lambda: clock["t"])
        packs = PackRegistry.from_dir(PLUGINS / "verification_packs")
        priors = SourceRegistry.from_yaml(PLUGINS / "source_priors" / "expense.yaml")
        loop = LearningLoop(
            repo, priors, default_outcome_adapters(), packs=packs, clock=lambda: clock["t"]
        )
        store = InMemoryEvidenceStore()
        pipeline = default_pipeline(
            store,
            policies=PolicyRegistry.from_dir(PLUGINS / "policy_packs"),
            packs=packs,
            reliability=priors,
            clock=lambda: clock["t"],
        )
        text = TextDocumentAdapter()
        receipt = text.extract(
            text.record(RECEIPT.format(amount=receipt_amount), source_type="receipt", case_id=CASE,
                        received_at=T),
            extracted_at=T,
        )  # fmt: skip
        rows = DbRowAdapter("expense_claims", ["claim_id"])
        row = rows.extract(
            rows.record(
                {"claim_id": CASE, "amount": receipt_amount, "currency": "EUR",
                 "category": "lodging", "employee_id": "E-17"},
                case_id=CASE, received_at=T,
            ),
            extracted_at=T,
        )  # fmt: skip
        for x in (receipt, row):
            store.ingest(x)
        total = next(e for e in receipt.evidence if "Total" in e.content)
        proposal = DecisionProposal(
            id="prop_exp_0099",
            agent_id="expense-agent",
            agent_version="1.2.0",
            task=Task(kind="expense_reimbursement", case_id=CASE),
            proposed_decision="approve",
            claims=(
                Claim(
                    id="clm_amount",
                    field="expense.amount",
                    value=claimed,
                    unit="EUR",
                    evidence_ids=(total.id,),
                ),
            ),
            evidence_refs=(total.id,),
            rationale=Rationale(text="Under the limit [clm_amount].", cited_ids=("clm_amount",)),
            submitted_at=T,
        )
        result = pipeline.audit(proposal)
        repo.save(result.trace)
        clock["t"] = T + timedelta(days=60)
        loop.record(
            OutcomeReport(
                trace_id=result.trace_id,
                adapter="revealed_decision",
                payload={"correct_decision": correct, "revealed_facts": {"expense.amount": truth}},
                observed_at=clock["t"],
                reported_by="expense-review",
            )
        )
        engine = AttributionEngine(
            loop,
            lambda trace: pipeline,
            settings=AttributionRegistry.from_dir(PLUGINS / "attribution"),
            reference=ProductionReference(),
            clock=lambda: clock["t"],
        )
        yield result.trace, engine


@pytest.fixture
def judged():
    with scenario(850.0, 850.0, 2400.0, "deny") as out:
        yield out


def test_the_understating_receipt_is_blamed(judged):
    trace, engine = judged
    assert trace.verdict.code.value in ("allow", "allow_with_warnings")
    a = engine.attribute(trace.trace_id)
    assert a is not None and a.regret == 1.0
    assert a.primary is ErrorCategory.BAD_EVIDENCE
    verdict = a.of(Concern.VERDICT)
    assert {c.source_type for c in verdict} <= {"receipt", "db.expense_claims"}
    assert "receipt" in {c.source_type for c in verdict}
    assert all(c.field == "expense.amount" for c in verdict)
    # the expense settings apply (their own costs), not the loan ones
    assert a.costs.needless_block == 0.3 and a.settings.startswith("expense@")
    # with the true amount the replay blocks: over the 2,000 EUR limit
    assert any(c.verdict.value == "block" for c in a.verdict_game.coalitions if c.players)


def test_a_claim_its_own_evidence_contradicts_is_the_agents_error():
    """The receipt is right (1,800 EUR); the agent claims 850. The auditor escalates (a
    contradicted claim; a person decides above 1,000), so no regret, but the proposal
    was wrong, and in production the agent's error is read from the trace."""
    with scenario(1800.0, 850.0, 1800.0, "deny") as (trace, engine):
        assert trace.verdict.code.value == "escalate_to_human"
        a = engine.attribute(trace.trace_id)
        assert a is not None and a.regret == 0.0 and a.proposal_wrong
        (cause,) = a.of(Concern.PROPOSAL)
        assert cause.category is ErrorCategory.AGENT_REASONING_ERROR
        assert cause.detail.value == "misreported_evidence"
        assert cause.node_id == "clm_amount" and cause.subject == "expense-agent@1.2.0"
