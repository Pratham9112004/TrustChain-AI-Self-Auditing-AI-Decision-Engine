"""Replay from a trace (ADR-036): the same inputs and component versions give the same
audit, and when they don't, the report says which stage diverged first."""

from __future__ import annotations

import pytest

from core.engine import AuditPipeline, default_pipeline
from core.engine.stages import default_stages
from core.explain import LLMSummarizer
from core.replay import ReplayStatus, replay, replay_only_llm, trace_store
from core.replay.replay import MAX_DIFFERENCES, first_divergent_stage, json_differences
from core.verification.llm import CachedLLM, InMemoryLLMCache, LLMEntailmentVerifier, MockLLM
from core.verification.pack import PackRegistry
from demos import phase3_verification as phase3
from demos import phase4_policy as phase4
from demos import phase5_confidence as phase5
from demos.mock_agent import propose
from demos.phase1_skeleton import build_pipeline
from tests.engine.builders import claim, evidence, fixed_clock, proposal, rule, source, store
from tests.engine.builders import standard_store as std

# ---------------------------------------------------------------- IDENTICAL


def test_the_phase1_audit_replays_identically():
    trace = build_pipeline().audit(propose()).trace
    report = replay(trace, lambda s: default_pipeline(s))
    assert report.status is ReplayStatus.IDENTICAL and report.identical
    assert report.replay_trace_id == trace.trace_id
    assert report.render() == f"replay of {trace.trace_id}: IDENTICAL"


@pytest.mark.parametrize("name", [v.name for v in phase5.VARIANTS])
def test_every_phase5_audit_replays_identically(name):
    """Covers all four verdict codes' inputs, priors on and off, and recorded samples."""
    trace = phase5.run()[name].trace
    priors = name != "no priors"
    report = replay(trace, lambda s: phase5._pipeline(s, priors=priors))
    assert report.identical, report.render()


def test_the_phase4_audits_replay_identically():
    for result in phase4.run().values():
        trace = result.trace
        pipe = lambda s: phase5._pipeline(s)  # noqa: E731 - same plugins as phase 4
        assert replay(trace, pipe).identical


def test_samples_are_replayed_from_their_record():
    trace = phase5.run()["unstable agent"].trace
    assert trace.self_consistency is not None and len(trace.self_consistency.samples) == 3
    assert replay(trace, phase5._pipeline).identical


def _phase3_pipeline(cache):
    def make(s):
        llm = replay_only_llm("mock", "mock-llm-1", cache)
        return default_pipeline(
            s,
            packs=PackRegistry.from_dir(phase3.PACKS),
            free_text=LLMEntailmentVerifier(llm),
            clock=fixed_clock,
        )

    return make


def test_an_llm_audit_replays_from_the_cache_alone():
    result, llm = phase3.run()
    assert result.trace.component_versions.llm is not None
    report = replay(result.trace, _phase3_pipeline(llm.cache))
    assert report.identical, report.render()


def test_an_llm_summary_replays_from_the_cache_alone():
    first = default_pipeline(std(), policy_rules=(rule(),), clock=fixed_clock).audit(proposal())
    text = f"The verdict is {first.verdict.name} [{first.trace.verdict.id}]. " + " ".join(
        f"See [{x}]." for x in sorted(first.trace.required_summary_citations())
    )
    mock = MockLLM(answers={first.trace.proposal.id: {"summary": text}}, key_tag="proposal")
    llm = CachedLLM(mock)
    trace = (
        default_pipeline(
            std(), policy_rules=(rule(),), clock=fixed_clock, summarizer=LLMSummarizer(llm)
        )
        .audit(first.trace.proposal)
        .trace
    )
    assert trace.summary.generator.startswith("llm:")

    def make(s, cache=llm.cache):
        summarizer = LLMSummarizer(replay_only_llm("mock", "mock-llm-1", cache))
        return default_pipeline(s, policy_rules=(rule(),), clock=fixed_clock, summarizer=summarizer)

    assert replay(trace, make).identical
    empty = replay(trace, lambda s: make(s, InMemoryLLMCache()))
    assert empty.status is ReplayStatus.FAILED and "LLMCacheMiss" in empty.error


def test_the_trace_alone_is_a_sufficient_evidence_store():
    trace = phase5.run()["conflicting file"].trace
    s = trace_store(trace)
    case = trace.case_id
    assert all(s.get_source(x.id, case) == x for x in trace.sources)
    assert set(s.list_evidence(case)) == set(trace.evidence)


# ---------------------------------------------------------------- not identical


def test_a_pipeline_with_other_versions_is_refused_before_it_runs():
    trace = phase5.run()["clean"].trace
    report = replay(trace, lambda s: phase5._pipeline(s, priors=False))
    assert report.status is ReplayStatus.VERSION_MISMATCH
    assert [m.split(":")[0] for m in report.version_mismatches] == ["source_priors"]
    assert "version source_priors: trace" in report.render()


def test_a_missing_cached_answer_fails_the_replay():
    result, _ = phase3.run()
    report = replay(result.trace, _phase3_pipeline(InMemoryLLMCache()))
    assert report.status is ReplayStatus.FAILED
    assert report.error.startswith("LLMCacheMiss")
    assert "error: LLMCacheMiss" in report.render()


def _audit_std():
    p = proposal([claim("clm_x", "ev_1")], cites=("ev_1",))
    return default_pipeline(std(), policy_rules=(rule(),), clock=fixed_clock).audit(p).trace


def test_a_changed_case_file_diverges_at_reference_resolution():
    trace = _audit_std()
    changed = store(source(), evidence(content="amount: 500"))
    report = replay(
        trace,
        lambda s: default_pipeline(s, policy_rules=(rule(),), clock=fixed_clock),
        store=changed,
    )
    assert report.status is ReplayStatus.DIVERGED
    assert report.first_divergent_stage == "resolve_references"
    assert any(d.startswith("$.evidence[0].content") for d in report.differences)
    assert "first divergent stage: resolve_references" in report.render()


def test_an_unversioned_setting_change_is_pinpointed():
    """The escalation threshold is a stage argument, not a version (a known gap): the
    versions match, the replay runs, and the divergence is traced to the confidence stage."""
    trace = _audit_std()

    def stricter(s):
        return AuditPipeline(default_stages(0.99), s, policy_rules=(rule(),), clock=fixed_clock)

    report = replay(trace, stricter)
    assert report.status is ReplayStatus.DIVERGED
    assert report.first_divergent_stage == "assess_confidence"


# ---------------------------------------------------------------- the diff helpers


def test_json_differences():
    assert json_differences({"a": 1}, {"a": 1}) == []
    assert json_differences({"a": 1, "b": 2}, {"a": 2, "c": 3}) == [
        "$.a: 1 -> 2",
        "$.b: present -> missing",
        "$.c: missing -> present",
    ]
    assert json_differences([1, [2]], [1, [3]]) == ["$[1][0]: 2 -> 3"]
    assert json_differences([1], [1, 2]) == ["$: [1] -> [1, 2]"]
    long = json_differences("x" * 100, "y")[0]
    assert long.endswith("... -> 'y'") and len(long) < 100
    many = json_differences(list(range(50)), list(range(1, 51)))
    assert len(many) == MAX_DIFFERENCES


def test_only_identifiers_differing_is_reported_as_trace():
    trace = _audit_std()
    a = trace.replay_view()
    b = {**a, "trace_id": "trc_other"}
    assert first_divergent_stage(a, b) == "trace"
    c = {**a, "summary": None}
    assert first_divergent_stage(a, c) == "summary"


def test_the_report_names_a_replay_under_another_trace_id():
    from core.replay import ReplayReport

    r = ReplayReport("trc_a", ReplayStatus.DIVERGED, replay_trace_id="trc_b")
    assert "replayed as trc_b" in r.render() and not r.identical
