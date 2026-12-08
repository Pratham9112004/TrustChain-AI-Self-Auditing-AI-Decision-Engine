"""The independent reviewer (ADR-055): advisory, validated, cached, and only ever adds
caution. High -> escalate, medium -> warn, low -> recorded; it never clears a blocker."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from core.contracts import (
    AuditTrace,
    BlockerCode,
    Claim,
    DecisionProposal,
    Rationale,
    ReviewFinding,
    StepKind,
    Task,
    VerdictCode,
    WarningCode,
)
from core.engine import InMemoryEvidenceStore, default_pipeline
from core.review import LLMReviewer, build_dossier, check_finding
from core.verification.llm import CachedLLM, InMemoryLLMCache, LLMProviderError, MockLLM
from core.verification.pack import PackRegistry, VerificationPack
from plugins.adapters import TextDocumentAdapter

NOW = datetime(2026, 12, 8, tzinfo=UTC)
PACK = VerificationPack.model_validate(
    {"pack": "r", "task_kinds": ["k"], "fields": {"cited.quote": {"type": "quote"}}}
)


def _store():
    store = InMemoryEvidenceStore()
    adapter = TextDocumentAdapter()
    record = adapter.record(
        "The app must run on a single small VM.\nBudget: 50 EUR per month.\n",
        source_type="project.requirements",
        case_id="C",
        received_at=NOW,
    )
    ext = adapter.extract(record, extracted_at=NOW)
    store.ingest(ext)
    return store, ext.evidence[0].id


def audit(answer=None, *, llm=None, quote="The app must run on a single small VM"):
    store, ev = _store()
    proposal = DecisionProposal(
        id="prop_r",
        agent_id="a",
        agent_version="1",
        task=Task(kind="k", case_id="C", description="Adopt Kubernetes"),
        proposed_decision="approve",
        claims=(Claim(id="clm_req", field="cited.quote", value=quote, evidence_ids=(ev,)),),
        evidence_refs=(ev,),
        rationale=Rationale(text="We adopt Kubernetes [clm_req].", cited_ids=("clm_req",)),
        submitted_at=NOW,
    )
    if llm is None:
        llm = MockLLM({"prop_r": answer}, key_tag="proposal") if answer is not None else None
    reviewer = LLMReviewer(llm) if llm is not None else None
    result = default_pipeline(store, packs=PackRegistry([PACK]), reviewer=reviewer).audit(proposal)
    return result, ev


def finding(severity, cited, text="Kubernetes needs a cluster; the requirement is one VM."):
    return {
        "severity": severity,
        "category": "requirement_mismatch",
        "text": text,
        "cited_ids": cited,
    }


def test_without_a_reviewer_there_is_no_review_step():
    result, _ = audit()
    assert StepKind.REVIEW not in {s.kind for s in result.trace.steps}
    assert result.trace.component_versions.reviewer is None
    assert "reviewer" not in json.loads(result.trace.model_dump_json())["component_versions"]
    assert result.verdict is VerdictCode.ALLOW


def test_a_high_finding_escalates_and_is_recorded_with_its_citations():
    _, ev = audit()
    result, _ = audit({"findings": [finding("high", [ev, "clm_req"])]})
    (rv,) = result.trace.review_findings
    assert rv.cited_ids == (ev, "clm_req")
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN
    assert [(b.code, b.subject) for b in result.trace.verdict.blockers] == [
        (BlockerCode.REVIEW_CONCERN, rv.id)
    ]
    step = next(s for s in result.trace.steps if s.kind is StepKind.REVIEW)
    assert step.outputs == (rv.id,) and "1 high" in step.summary
    assert result.trace.component_versions.reviewer.startswith("llm_review@1.0.0+mock:")
    assert rv.id in result.trace.summary.cited_ids  # a blocker subject is always cited


def test_a_medium_finding_warns_and_a_low_one_changes_nothing():
    _, ev = audit()
    medium, _ = audit({"findings": [finding("medium", [ev])]})
    assert medium.verdict is VerdictCode.ALLOW_WITH_WARNINGS
    assert [w.code for w in medium.trace.verdict.warnings] == [WarningCode.REVIEW_CONCERN]
    low, _ = audit({"findings": [finding("low", [ev])]})
    assert low.verdict is VerdictCode.ALLOW
    assert len(low.trace.review_findings) == 1


def test_the_reviewer_never_clears_a_blocker():
    """A misquote is not rescued by a reviewer that says everything is fine."""
    result, _ = audit({"findings": []}, quote="The app may run anywhere")
    assert result.trace.review_findings == ()
    assert result.verdict is not VerdictCode.ALLOW


def test_findings_that_cite_unknown_or_forbidden_ids_are_dropped():
    _, ev = audit()
    answer = {
        "findings": [
            finding("high", ["ev_invented"]),
            finding("high", []),
            {"severity": "urgent", "category": "other", "text": "x", "cited_ids": [ev]},
            finding("medium", [ev], text="   "),
            "not an object",
            finding("low", [ev]),
        ]
    }
    result, _ = audit(answer)
    assert [f.severity.value for f in result.trace.review_findings] == ["low"]
    step = next(s for s in result.trace.steps if s.kind is StepKind.REVIEW)
    assert "5 finding(s) failed validation" in step.summary
    assert "not in the dossier" in step.summary
    assert result.verdict is VerdictCode.ALLOW


def test_an_unreadable_or_refused_review_adds_nothing_and_says_so():
    result, _ = audit("this is not json")
    step = next(s for s in result.trace.steps if s.kind is StepKind.REVIEW)
    assert "not valid JSON" in step.summary and result.verdict is VerdictCode.ALLOW

    class Refuses:
        provider, model = "mock", "refuser"

        def complete(self, request):
            raise LLMProviderError("declined")

    result, _ = audit(llm=Refuses())
    step = next(s for s in result.trace.steps if s.kind is StepKind.REVIEW)
    assert "no usable answer" in step.summary


def test_reviews_are_cached_so_a_second_run_costs_nothing():
    _, ev = audit()
    mock = MockLLM({"prop_r": {"findings": [finding("medium", [ev])]}}, key_tag="proposal")
    llm = CachedLLM(mock, InMemoryLLMCache())
    a, _ = audit(llm=llm)
    b, _ = audit(llm=llm)
    assert len(mock.requests) == 1 and llm.hits == 1
    assert a.trace.replay_view() == b.trace.replay_view()


def test_the_dossier_marks_untrusted_text_and_lists_citable_ids():
    result, ev = audit()
    dossier, allowed = build_dossier(result.trace)
    assert 'trust="untrusted"' in dossier
    assert "We adopt Kubernetes" in dossier and "single small VM" in dossier
    assert {"prop_r", "clm_req", ev} <= allowed
    assert result.trace.verdict.id not in allowed  # the verdict doesn't exist yet at review time


def test_check_finding_truncates_long_text_and_dedupes_citations():
    out = check_finding(
        {"severity": "low", "category": "other", "text": "x " * 900, "cited_ids": ["ev_a", "ev_a"]},
        frozenset({"ev_a"}),
    )
    assert not isinstance(out, str)
    assert len(out.text) == 1000 and out.cited_ids == ("ev_a",)


def test_the_contract_refuses_findings_that_cite_the_verdict_or_twice():
    with pytest.raises(ValidationError, match="cannot cite"):
        ReviewFinding(id="rv_x", severity="low", category="other", text="t", cited_ids=("vd_x",))
    with pytest.raises(ValidationError, match="twice"):
        ReviewFinding(
            id="rv_x", severity="low", category="other", text="t", cited_ids=("ev_a", "ev_a")
        )


def test_the_trace_rejects_a_finding_whose_citation_does_not_resolve():
    _, ev = audit()
    result, _ = audit({"findings": [finding("low", [ev])]})
    data = json.loads(result.trace.model_dump_json())
    data["review_findings"][0]["cited_ids"] = ["ev_gone"]
    with pytest.raises(ValidationError, match="unknown id"):
        AuditTrace.model_validate(data)
    data = json.loads(result.trace.model_dump_json())
    data["review_findings"][0]["severity"] = "high"  # the verdict no longer follows
    with pytest.raises(ValidationError, match="misses blocker"):
        AuditTrace.model_validate(data)
