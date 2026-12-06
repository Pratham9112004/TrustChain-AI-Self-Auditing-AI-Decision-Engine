"""End-to-end scenarios through the full default pipeline.

Every result is checked the way an external consumer would: the trace must validate
against the committed JSON Schemas and survive a JSON round trip unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from core.contracts import (
    AuditedDecision,
    BlockerCode,
    Decision,
    Rationale,
    ToolCall,
    UnsupportedReason,
    VerdictCode,
    VerificationStatus,
)
from tests.engine.builders import (
    T0,
    claim,
    evidence,
    pipeline,
    proposal,
    rule,
    source,
    standard_store,
    store,
)

SCHEMAS = Path(__file__).resolve().parents[2] / "docs" / "schemas"
VALIDATOR = jsonschema.Draft202012Validator(
    json.loads((SCHEMAS / "audited_decision.schema.json").read_text(encoding="utf-8"))
)


def audit(p, store=None, rules=()) -> AuditedDecision:
    result = pipeline(store, rules).audit(p)
    payload = result.model_dump_json()
    VALIDATOR.validate(json.loads(payload))
    assert AuditedDecision.model_validate_json(payload) == result
    return result


def blocker_codes(result) -> set[BlockerCode]:
    return {b.code for b in result.trace.verdict.blockers}


# ---------------------------------------------------------------------- proposed decisions


@pytest.mark.parametrize("proposed", ["approve", "deny", "escalate_to_human"])
def test_a_supported_proposal_with_nothing_against_it_keeps_its_decision(proposed):
    """One deterministically SUPPORTED claim on a source with no declared prior (0.5):
    confidence 0.5 ** 0.5 (source reliability counts half), above the 0.5 threshold."""
    result = audit(proposal([claim("clm_a", "ev_1")], decision=proposed))
    assert result.trace.verdict.proposed_decision is Decision(proposed)
    assert result.verdict is VerdictCode.ALLOW
    assert result.trace.verdict.blockers == ()
    conf = result.trace.verdict.confidence
    assert conf.overall == pytest.approx(0.5**0.5, abs=1e-6)
    assert not conf.is_probability


def test_a_proposal_whose_only_claim_is_unsupported_escalates_on_low_confidence():
    """An UNSUPPORTED claim blocks nothing by itself; zero claim support does."""
    result = audit(proposal([claim("clm_a")]))  # cites nothing
    assert result.trace.verifications[0].status is VerificationStatus.UNSUPPORTED
    assert result.trace.verdict.confidence.overall == 0.0
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN
    assert blocker_codes(result) == {BlockerCode.LOW_CONFIDENCE}


# ---------------------------------------------------------------------- evidence resolution


def test_shared_reference_data_resolves_in_any_case():
    p = proposal([claim("clm_rate", "ev_shared", field="x.rate", value=0.05)], case_id="C-77")
    t = audit(p).trace
    assert [e.id for e in t.evidence] == ["ev_shared"]
    assert [s.id for s in t.sources] == ["src_shared"]
    assert t.unresolved_refs == ()


def test_another_cases_evidence_is_unresolved_and_not_leaked_into_the_trace():
    t = audit(proposal([claim("clm_a", "ev_other")])).trace
    assert t.unresolved_refs == ("ev_other",)
    assert [e.id for e in t.evidence] == ["ev_1"]  # this case's own file, swept
    assert [s.id for s in t.sources] == ["src_1"]
    assert t.verifications[0].reason is UnsupportedReason.NO_RESOLVABLE_CITATION


def test_bibliography_only_evidence_is_resolved_too():
    t = audit(proposal(extra_refs=["ev_1"])).trace
    assert [e.id for e in t.evidence] == ["ev_1"]


def test_evidence_cited_by_several_claims_appears_once():
    p = proposal([claim("clm_a", "ev_1"), claim("clm_b", "ev_1", field="x.other")])
    t = audit(p).trace
    assert [e.id for e in t.evidence] == ["ev_1"]
    assert [v.checked_evidence_ids for v in t.verifications] == [("ev_1",), ("ev_1",)]


def test_agent_citing_a_source_directly_in_its_rationale():
    t = audit(proposal(cites=["src_1", "src_other"])).trace
    assert [s.id for s in t.sources] == ["src_1"]
    assert t.unresolved_refs == ("src_other",)


# ---------------------------------------------------------------------- claims and tool calls


def test_derived_claims_are_never_ungrounded():
    p = proposal(
        [
            claim("clm_income", "ev_1"),
            claim("clm_ratio", derived_from=("clm_income",), derivation="ratio_v1", value=0.3),
            claim("clm_ratio2", derived_from=("clm_ratio",), derivation="double_v1", value=0.6),
        ]
    )
    reasons = {v.claim_id: v.reason for v in audit(p).trace.verifications}
    assert reasons == {
        "clm_income": None,  # supported: "amount: 10" holds the claimed 10
        "clm_ratio": UnsupportedReason.DERIVATION_UNKNOWN,
        "clm_ratio2": UnsupportedReason.DERIVATION_UNKNOWN,
    }


def test_tool_calls_are_resolved_case_scoped():
    calls = [
        ToolCall(
            id="tc_ok", tool="lookup", called_at=T0, status="ok", result_source_ids=("src_1",)
        ),
        ToolCall(
            id="tc_foreign",
            tool="lookup",
            called_at=T0,
            status="ok",
            result_source_ids=("src_other",),
        ),
        ToolCall(id="tc_failed", tool="lookup", called_at=T0, status="error"),
    ]
    t = audit(proposal(tool_calls=calls)).trace
    assert [s.id for s in t.sources] == ["src_1"]
    assert t.unresolved_refs == ("src_other",)


def test_unicode_and_free_form_context_are_preserved_and_hashed():
    s = standard_store()
    s.add_source(source("src_u"))
    s.add_evidence(evidence("ev_u", "src_u", content="Montant : 412,50 € — reçu n°7 ✓"))
    p = proposal([claim("clm_u", "ev_u", field="x.label", value="reçu ✓")])
    p_ctx = p.model_copy(update={"context": {"notes": ["日本語", {"nested": True}]}})
    a, b = audit(p, s), audit(p_ctx, s)
    by_id = {e.id: e for e in a.trace.evidence}
    assert by_id["ev_u"].content == "Montant : 412,50 € — reçu n°7 ✓"
    assert b.trace.proposal.context == {"notes": ["日本語", {"nested": True}]}
    assert a.trace.proposal_hash != b.trace.proposal_hash
    assert a.trace_id != b.trace_id


# ---------------------------------------------------------------------- policy snapshot


#: A claim about another field: the rule on x.amount has nothing to read.
OFF_FIELD = proposal([claim("clm_a", "ev_1", field="x.other")])


@pytest.mark.parametrize(
    ("on_missing", "expected"),
    [
        (
            "escalate",
            {
                BlockerCode.POLICY_NOT_EVALUABLE,
                BlockerCode.BLOCKING_MISSING_INFO,
                BlockerCode.LOW_CONFIDENCE,
            },
        ),
        ("flag", {BlockerCode.LOW_CONFIDENCE}),  # the missing item only degrades
    ],
)
def test_each_rule_effect_maps_to_the_right_blocker(on_missing, expected):
    result = audit(OFF_FIELD, rules=[rule(on_missing=on_missing)])
    assert blocker_codes(result) == expected
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN


def test_a_rule_that_denies_when_its_field_is_missing_escalates_rather_than_blocks():
    """Missing information is not a violation: nothing failed, so a person decides."""
    result = audit(OFF_FIELD, rules=[rule(on_missing="deny")])
    assert BlockerCode.POLICY_NOT_EVALUABLE in blocker_codes(result)
    assert BlockerCode.POLICY_DENY not in blocker_codes(result)
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN


#: The case file says 500, and the rule caps x.amount at 100.
OVER_LIMIT = (source(), evidence(content="amount: 500"))


def test_approving_over_a_hard_limit_is_blocked():
    result = audit(
        proposal([claim("clm_a", "ev_1", value=500)]), store(*OVER_LIMIT), rules=[rule()]
    )
    assert result.trace.policy_results[0].status.value == "fail"
    assert BlockerCode.POLICY_DENY in blocker_codes(result)
    assert result.verdict is VerdictCode.BLOCK
    assert not result.may_execute and not result.requires_human
    assert "[" + result.trace.policy_results[0].id + "]" in result.trace.summary.text


@pytest.mark.parametrize("proposed", ["deny", "escalate_to_human"])
def test_a_proposal_that_respects_the_hard_limit_is_allowed_with_a_warning(proposed):
    result = audit(
        proposal([claim("clm_a", "ev_1", value=500)], decision=proposed),
        store(*OVER_LIMIT),
        rules=[rule()],
    )
    pr = result.trace.policy_results[0]
    assert result.trace.verdict.blockers == ()
    assert [w.key for w in result.trace.verdict.warnings] == [("policy_deny_agreed", pr.id)]
    assert result.verdict is VerdictCode.ALLOW_WITH_WARNINGS and result.may_execute


def test_a_failing_rule_denies_on_the_supported_value():
    over = store(source(), evidence(content="amount: 250"))
    result = audit(proposal([claim("clm_a", "ev_1", value=250)]), over, rules=[rule()])
    (pr,) = result.trace.policy_results
    assert (pr.status.value, pr.effect.value, pr.observed_value) == ("fail", "deny", 250)
    assert BlockerCode.POLICY_DENY in blocker_codes(result)


def test_rationale_citing_rules_inside_and_outside_the_snapshot():
    t = audit(proposal(cites=["rule_max_x", "rule_gone"]), rules=[rule()]).trace
    assert t.unresolved_refs == ("rule_gone",)


# ---------------------------------------------------------------------- scale and reuse


def test_a_large_proposal_keeps_the_verdict_rationale_bounded():
    claims = [claim(f"clm_{i}", f"ev_missing_{i}", field=f"x.f{i}") for i in range(400)]
    result = audit(proposal(claims))
    assert len(result.trace.unresolved_refs) == 400
    v = result.trace.verdict
    assert len(v.blockers) == 401 and len(v.warnings) == 400
    assert len(v.rationale.text) < 800
    assert "and 395 more" in v.rationale.text
    assert len(v.rationale.cited_ids) == 5  # the five unsupported claims it lists
    assert "and 392 more" in result.trace.summary.text


def test_one_pipeline_audits_many_proposals_without_state_leaking():
    p1 = proposal([claim("clm_a", "ev_1")], pid="prop_one")
    p2 = proposal([claim("clm_a", "ev_nope")], pid="prop_two")
    shared = pipeline()
    first = shared.audit(p1)
    shared.audit(p2)
    again = shared.audit(p1)
    assert first.trace.replay_view() == again.trace.replay_view()


def test_auditing_does_not_change_the_store():
    s = standard_store()
    before = (dict(s._sources), dict(s._evidence))
    audit(proposal([claim("clm_a", "ev_1"), claim("clm_b", "ev_nope")]), s)
    assert (dict(s._sources), dict(s._evidence)) == before


def test_the_agents_proposal_is_embedded_byte_for_byte():
    p = proposal(
        [claim("clm_a", "ev_1", confidence=0.99)],
        cites=["clm_a", "ev_1"],
    ).model_copy(update={"rationale": Rationale(text="see [clm_a]", cited_ids=("clm_a",))})
    t = audit(p).trace
    assert t.proposal.model_dump_json() == p.model_dump_json()
    assert t.proposal_hash == p.content_hash()
