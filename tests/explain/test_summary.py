"""The plain-language summary (ADR-034): the template is always valid; an LLM summary is
kept only if every citation checks out, and otherwise falls back with the reason."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.contracts import (
    AuditSummary,
    AuditTrace,
    SummaryFallback,
    VerdictCode,
    summary_problems,
)
from core.contracts.rationale import CITATION_RE
from core.contracts.summary import sentences
from core.engine import default_pipeline
from core.explain.llm import RESPONSE_SCHEMA, SUMMARY_PROMPT_VERSION, LLMSummarizer, audit_digest
from core.explain.template import MAX_WARNING_CITES, TemplateSummarizer
from core.verification.llm import MockLLM
from core.verification.llm.provider import LLMProviderError, LLMRequest, LLMResponse
from tests.engine.builders import (
    claim,
    evidence,
    fixed_clock,
    proposal,
    rule,
    source,
    standard_store,
    store,
)

OVER = store(source(), evidence(content="amount: 500"))


def run(p, s=None, rules=None, summarizer=None) -> AuditTrace:
    pipe = default_pipeline(
        s if s is not None else standard_store(),
        policy_rules=(rule(),) if rules is None else tuple(rules),
        clock=fixed_clock,
        summarizer=summarizer,
    )
    return pipe.audit(p).trace


CASES = {
    VerdictCode.ALLOW: lambda: run(proposal([claim("clm_x", "ev_1")])),
    VerdictCode.ALLOW_WITH_WARNINGS: lambda: run(
        proposal([claim("clm_x", "ev_1", value=500)], decision="deny"), OVER
    ),
    VerdictCode.ESCALATE_TO_HUMAN: lambda: run(proposal()),  # the rule can't be evaluated
    VerdictCode.BLOCK: lambda: run(proposal([claim("clm_x", "ev_1", value=500)]), OVER),
}


@pytest.fixture(params=list(CASES), ids=lambda c: c.name)
def trace(request) -> AuditTrace:
    t = CASES[request.param]()
    assert t.verdict.code is request.param
    return t


def bare(trace: AuditTrace) -> AuditTrace:
    """The trace as the assembler has it before summarizing: no summary yet."""
    return AuditTrace(**{**dict(trace), "summary": None})


def good_text(trace: AuditTrace) -> str:
    """A summary that follows every rule: names the verdict, cites everything required."""
    must = sorted(trace.required_summary_citations() - {trace.verdict.id})
    text = f"The verdict is {trace.verdict.code.name} [{trace.verdict.id}]."
    if must:
        text += " It rests on " + ", ".join(f"[{x}]" for x in must) + "."
    return text


def llm(answer, **kw) -> LLMSummarizer:
    return LLMSummarizer(MockLLM(default=answer, **kw))


# ---------------------------------------------------------------- template


def test_the_template_summary_is_always_valid(trace):
    s = trace.summary
    assert s is not None and s.generator == "template" and s.fallback_reason is None
    assert summary_problems(s, trace) == []
    assert trace.verdict.code.name in s.text
    assert trace.required_summary_citations() <= set(s.cited_ids)
    assert all(CITATION_RE.search(x) for x in sentences(s.text))


def test_the_template_is_deterministic(trace):
    again = TemplateSummarizer().summarize(bare(trace))
    assert again == trace.summary


def test_the_template_says_which_side_of_the_threshold_confidence_is():
    t = run(proposal())
    assert "below" in t.summary.text or "at or above" in t.summary.text


def test_the_template_caps_long_warning_lists():
    n = MAX_WARNING_CITES + 3
    t = run(proposal([claim(f"clm_{i}", field=f"x.f{i}") for i in range(n)]), rules=())
    assert len(t.verdict.warnings) == n  # every claim is unsupported: one warning each
    assert "and 3 more" in t.summary.text
    assert summary_problems(t.summary, t) == []


def test_unresolved_references_are_named_but_not_cited():
    t = run(proposal([claim("clm_x", "ev_nope")]))
    assert "ev_nope" in t.summary.text and "[ev_nope]" not in t.summary.text


# ---------------------------------------------------------------- LLM accepted


def test_a_valid_llm_summary_is_kept(trace):
    text = good_text(trace)
    s = llm({"summary": text}).summarize(bare(trace))
    assert s.text == text and s.fallback_reason is None
    assert s.generator == "llm:mock-llm-1"
    assert s.generator_version == f"1.0.0+{SUMMARY_PROMPT_VERSION}"
    AuditTrace(**{**dict(trace), "summary": s})  # and the trace accepts it


def test_the_pipeline_records_the_llm_summary_and_its_version():
    first = run(proposal([claim("clm_x", "ev_1", value=500)]), OVER)
    mock = MockLLM(answers={first.proposal.id: {"summary": good_text(first)}}, key_tag="proposal")
    t = run(first.proposal, OVER, summarizer=LLMSummarizer(mock))
    assert t.summary.generator.startswith("llm:") and t.summary.text == good_text(first)
    assert t.component_versions.summarizer == (
        f"llm_summary@1.0.0+mock:mock-llm-1@{SUMMARY_PROMPT_VERSION}+template_summary@1.0.0"
    )
    (request,) = mock.requests
    assert request.purpose == "audit_summary" and request.response_schema == RESPONSE_SCHEMA
    assert request.tags["proposal"] == first.proposal.id


def test_the_digest_holds_auditor_findings_not_agent_text():
    t = run(proposal([claim("clm_x", "ev_1", value=500)]), OVER)
    d = audit_digest(t)
    assert d["verdict"] == {
        "id": t.verdict.id,
        "code": "BLOCK",
        "proposed_action": t.proposal.proposed_decision,
    }
    assert set(d["must_cite"]) == t.required_summary_citations()
    assert "rationale" not in str(d["case"])
    assert "run_id" not in str(d)  # same request on replay, so the cache hits


# ---------------------------------------------------------------- LLM rejected


class Refusing:
    provider, model = "mock", "refuser"

    def complete(self, request: LLMRequest) -> LLMResponse:
        raise LLMProviderError("refused")


def _escalated() -> AuditTrace:
    return bare(CASES[VerdictCode.ESCALATE_TO_HUMAN]())


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({"summary": None}, SummaryFallback.LLM_ABSTAINED),
        ({"summary": "   "}, SummaryFallback.LLM_ABSTAINED),
        ("not json", SummaryFallback.LLM_MALFORMED_RESPONSE),
        ({"text": "wrong key"}, SummaryFallback.LLM_MALFORMED_RESPONSE),
        (["summary"], SummaryFallback.LLM_MALFORMED_RESPONSE),
        ({"summary": 42}, SummaryFallback.LLM_MALFORMED_RESPONSE),
        ({"summary": "x [vd_0] " * 500}, SummaryFallback.LLM_MALFORMED_RESPONSE),
        (lambda t: f"{good_text(t)} Nothing else matters.", SummaryFallback.UNCITED_SENTENCE),
        (lambda t: f"{good_text(t)} See [ev_ghost].", SummaryFallback.UNKNOWN_CITATION),
        (
            lambda t: f"The verdict is ESCALATE_TO_HUMAN [{t.verdict.id}].",
            SummaryFallback.MISSING_REQUIRED_CITATION,
        ),
        (
            lambda t: good_text(t).replace("ESCALATE_TO_HUMAN", "ALLOW"),
            SummaryFallback.WRONG_VERDICT,
        ),
        (
            lambda t: good_text(t) + " It is not a BLOCK [" + t.verdict.id + "].",
            SummaryFallback.WRONG_VERDICT,
        ),
    ],
)
def test_a_bad_llm_summary_falls_back_to_the_template(answer, reason):
    t = _escalated()
    if callable(answer):
        answer = {"summary": answer(t)}
    s = llm(answer).summarize(t)
    assert s.fallback_reason is reason
    assert s.generator == "template"
    assert s.text == TemplateSummarizer().summarize(t).text


def test_a_provider_refusal_falls_back_to_the_template():
    s = LLMSummarizer(Refusing()).summarize(_escalated())
    assert s.generator == "template"
    assert s.fallback_reason is SummaryFallback.LLM_MALFORMED_RESPONSE


def test_the_default_mock_answer_falls_back():
    """MockLLM's default answer is not a summary, so a summarizer wired to it always
    falls back: tests without scripted summaries stay on the template."""
    s = LLMSummarizer(MockLLM()).summarize(_escalated())
    assert s.generator == "template" and s.fallback_reason is not None


# ---------------------------------------------------------------- the contract


def test_a_hand_edited_summary_is_rejected_by_the_trace(trace):
    forged = AuditSummary(
        text=f"All is well, verdict ALLOW [{trace.verdict.id}]. See [ev_ghost].",
        cited_ids=(trace.verdict.id, "ev_ghost"),
        generator="template",
        generator_version="1.0.0",
    )
    with pytest.raises(ValidationError, match="summary cites ev_ghost"):
        AuditTrace(**{**dict(trace), "summary": forged})


@pytest.mark.parametrize(
    ("data", "match"),
    [
        ({"text": "A [vd_1].", "cited_ids": ["vd_2"]}, "exactly the inline citations"),
        ({"text": "A [vd_1]. B [vd_1].", "cited_ids": ["vd_1", "vd_1"]}, "cited id twice"),
        ({"text": "A [vd_1]. B.", "cited_ids": ["vd_1"]}, "uncited: 'B.'"),
        (
            {
                "text": "A [vd_1].",
                "cited_ids": ["vd_1"],
                "generator": "llm:x",
                "fallback_reason": "llm_abstained",
            },
            "only a template summary",
        ),
    ],
)
def test_summary_contract(data, match):
    base = {"generator": "template", "generator_version": "1.0.0"}
    with pytest.raises(ValidationError, match=match):
        AuditSummary.model_validate(base | data)


def test_sentences_split_on_terminal_punctuation_only():
    assert sentences(" A [x_1]. B? C! ") == ["A [x_1].", "B?", "C!"]
    assert sentences("Rule v1.2 holds [x_1].") == ["Rule v1.2 holds [x_1]."]
