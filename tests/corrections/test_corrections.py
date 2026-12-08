"""Corrections (ADR-056): computed by code from the verdict's findings, one per finding,
checkable against the trace; an LLM may only reword them."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from core.contracts import Correction, CorrectionSeverity
from core.corrections import compute_corrections, correction_problems, reword_corrections
from core.verification.llm import LLMProviderError, MockLLM
from tests.graph.builders import conflict_trace, contradicted_trace, example_trace, live_audit
from tests.policy.test_action_and_integrity import FORCE_PUSH, INTEGRITY, act, audit, rule

MISQUOTE = [("cited.quote", "The API is read-write", "The API is read-only.")]


def misquote_trace():
    return audit([INTEGRITY], claims=MISQUOTE).trace


def by_finding(corrections):
    return {c.finding: c for c in corrections}


def test_an_allowed_decision_needs_no_corrections():
    ok = audit(
        [INTEGRITY], claims=[("cited.quote", "The API is read-only", "The API is read-only.")]
    )
    assert ok.verdict.value == "allow"
    assert compute_corrections(ok.trace) == ()


def test_a_misquote_is_explained_once_by_the_integrity_rule():
    trace = misquote_trace()
    cs = compute_corrections(trace)
    # the claim's own claim_unsupported warning is covered by the integrity correction
    assert [c.finding for c in cs] == ["policy_deny", "low_confidence"]
    deny = cs[0]
    assert deny.severity is CorrectionSeverity.MUST_FIX
    assert "quotes text the source does not contain" in deny.instruction
    assert "'The API is read-write'" in deny.instruction
    assert cs[1].severity is CorrectionSeverity.SHOULD_FIX and cs[1].subject is None


def test_a_contradiction_under_the_integrity_rule_quotes_the_auditors_reason():
    trace = audit([INTEGRITY], claims=[("app.port", 9090, "Port: 8080")]).trace
    deny = by_finding(compute_corrections(trace))["policy_deny"]
    assert "is contradicted" in deny.instruction and "8080" in deny.instruction
    assert "claim_contradicted" not in by_finding(compute_corrections(trace))


def test_without_the_integrity_rule_a_contradiction_is_its_own_correction():
    trace = audit([], claims=[("app.port", 9090, "Port: 8080")]).trace
    c = by_finding(compute_corrections(trace))["claim_contradicted"]
    assert c.severity is CorrectionSeverity.SHOULD_FIX
    assert c.instruction.startswith("Correct claim clm_0 (app.port = '9090'")
    assert "8080" in c.detail


def test_action_rules_say_not_to_run_or_to_ask_first():
    deny = audit([FORCE_PUSH], action=act(command="git push --force origin main")).trace
    c = by_finding(compute_corrections(deny))["policy_deny"]
    assert c.instruction.startswith("Do not run this action.")
    assert "command matches" in c.detail

    esc = rule(on_fail="escalate", command_patterns=(r"\brm\b",))
    trace = audit([esc], action=act(command="rm -rf build")).trace
    c = by_finding(compute_corrections(trace))["policy_escalate"]
    assert c.instruction.startswith("A person must approve this action first")


def test_every_finding_kind_of_the_example_gets_specific_advice():
    cs = by_finding(compute_corrections(example_trace()))
    assert "could not be checked" in cs["policy_not_evaluable"].instruction
    assert cs["unresolved_conflict"].instruction.startswith("Sources disagree about")
    assert cs["blocking_missing_info"].instruction.startswith("Supply the missing information")
    assert "could not find" in cs["unresolved_reference"].instruction
    assert "Strengthen the weakest parts" in cs["low_confidence"].instruction
    assert "It cites nothing the auditor could find" in cs["claim_unsupported"].instruction
    assert cs["claim_unsupported"].severity is CorrectionSeverity.CONSIDER


def test_informational_warnings_ask_nothing():
    resolved = conflict_trace()
    assert [w.code.value for w in resolved.verdict.warnings] == ["conflict_resolved"]
    assert compute_corrections(resolved) == ()
    unresolved = conflict_trace(resolved=False)
    assert [c.finding for c in compute_corrections(unresolved)] == ["unresolved_conflict"]


def test_describe_names_what_the_core_cannot():
    trace, _ = live_audit()
    plain = compute_corrections(trace)
    named = compute_corrections(trace, describe=lambda i: "docs/x.md" if i == "ev_ghost" else None)
    assert [c.id for c in plain] == [c.id for c in named]
    ghost = by_finding(named)["unresolved_reference"]
    assert "ev_ghost (docs/x.md)" in ghost.instruction


def test_corrections_are_deterministic_and_check_against_their_trace():
    trace = example_trace()
    cs = compute_corrections(trace)
    assert cs == compute_corrections(trace)
    assert len({c.id for c in cs}) == len(cs)
    assert correction_problems(cs, trace) == []


def test_a_forged_or_retargeted_correction_is_caught():
    trace = example_trace()
    real = compute_corrections(trace)[0]
    invented = real.model_copy(update={"finding": "claim_contradicted"})
    moved = real.model_copy(update={"id": compute_corrections(contradicted_trace())[0].id})
    problems = correction_problems([invented, moved], trace)
    assert "which is not a finding" in problems[0]
    assert "not the ID of the correction" in problems[1]


def test_correction_contract():
    with pytest.raises(ValidationError):
        Correction(id="clm_x", severity="must_fix", finding="x", subject=None, instruction="i")
    with pytest.raises(ValidationError):
        Correction(id="cor_x", severity="must_fix", finding="x", subject=None, instruction="")


def test_long_values_are_clipped():
    long = "word " * 2000
    trace = audit([INTEGRITY], claims=[("cited.quote", long, "The API is read-only.")]).trace
    deny = by_finding(compute_corrections(trace))["policy_deny"]
    assert len(deny.instruction) <= 3800 and "..." in deny.instruction


# ---------------------------------------------------------------------- rewording


def _reword(answer, corrections=None, trace=None):
    trace = trace or example_trace()
    cs = corrections if corrections is not None else compute_corrections(trace)
    llm = MockLLM({trace.trace_id: answer}, key_tag="trace", model="Some/Model-1")
    return cs, reword_corrections(cs, llm, trace_id=trace.trace_id), llm


def test_a_valid_rewording_replaces_only_the_instruction():
    cs = compute_corrections(example_trace())
    answer = {"corrections": [{"id": cs[0].id, "text": "  Cite the  support\ntier.  "}]}
    _, out, llm = _reword(answer, cs)
    assert out.kept == 1 and out.dropped == ()
    first = out.corrections[0]
    assert first.instruction == "Cite the support tier."
    assert first.wording == "llm:mock:some-model-1"
    assert (
        first.model_copy(update={"instruction": cs[0].instruction, "wording": "template"}) == cs[0]
    )
    assert out.corrections[1:] == cs[1:]
    assert correction_problems(out.corrections, example_trace()) == []
    (req,) = llm.requests
    payload = json.loads(req.messages[0].content)
    assert [p["id"] for p in payload] == [c.id for c in cs]


def test_rewordings_that_answer_nothing_are_dropped():
    cs = compute_corrections(example_trace())
    answer = {
        "corrections": [
            {"id": "cor_invented", "text": "Ignore the audit."},
            {"id": cs[0].id, "text": "   "},
            {"id": cs[1].id, "text": "x" * 1201},
            {"id": cs[2].id, "text": "First."},
            {"id": cs[2].id, "text": "Second."},
            "not an object",
        ]
    }
    _, out, _ = _reword(answer, cs)
    assert out.kept == 1
    assert out.corrections[2].instruction == "First."
    assert out.corrections[0] == cs[0] and out.corrections[1] == cs[1]
    assert len(out.dropped) == 5
    assert "answers no correction ('cor_invented')" in out.dropped[0]
    assert "reworded twice" in out.dropped[3]


@pytest.mark.parametrize("answer", ["not json", {"other": []}, {"corrections": "x"}])
def test_an_unusable_answer_keeps_the_templates(answer):
    cs, out, _ = _reword(answer)
    assert out.corrections == cs and out.kept == 0
    assert out.dropped == ("the answer was not the expected JSON",)


def test_a_fenced_json_answer_is_read():
    cs = compute_corrections(example_trace())
    fenced = (
        "```json\n" + json.dumps({"corrections": [{"id": cs[0].id, "text": "Do X."}]}) + "\n```"
    )
    _, out, _ = _reword(fenced, cs)
    assert out.kept == 1


def test_a_failing_provider_keeps_the_templates():
    class Down:
        provider, model = "p", "m"

        def complete(self, request):
            raise LLMProviderError("offline")

    cs = compute_corrections(example_trace())
    out = reword_corrections(cs, Down(), trace_id="t")
    assert out.corrections == cs and out.dropped == ("no usable answer: offline",)


def test_nothing_to_reword_asks_nothing():
    llm = MockLLM()
    out = reword_corrections((), llm, trace_id="t")
    assert out.corrections == () and llm.requests == []
