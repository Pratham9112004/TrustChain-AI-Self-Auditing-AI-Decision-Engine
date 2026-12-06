"""Each stage on its own, run against a hand-built AuditContext."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from core.contracts import (
    AuditStep,
    BlockerCode,
    ConfidenceBreakdown,
    ConfidenceComponent,
    PolicyStatus,
    RuleEffect,
    StepKind,
    ToolCall,
    UnsupportedReason,
    VerdictCode,
    VerificationStatus,
)
from core.engine import StageContractError
from core.engine.stages import (
    ClaimVerifier,
    CompletenessChecker,
    ConflictDetector,
    EvidenceConfidence,
    PolicyEvaluator,
    ReferenceResolver,
    TraceAssembler,
    VerdictEngine,
)
from tests.engine.builders import T0, claim, context, evidence, proposal, rule, stored


def confident(threshold: float = 0.5) -> ConfidenceBreakdown:
    return ConfidenceBreakdown(
        overall=0.9,
        method="test",
        components=(ConfidenceComponent(name="t", value=0.9, weight=1.0, explanation="test"),),
        escalation_threshold=threshold,
    )


def resolved_ctx(p, **kw):
    """Context after the resolver stage has run."""
    ctx = context(p, **kw)
    return replace(ctx, **ReferenceResolver().run(ctx).updates)


# ---------------------------------------------------------------------- resolve references


def test_resolver_fetches_cited_evidence_with_its_source():
    out = ReferenceResolver().run(context(proposal([claim("clm_a", "ev_1")])))
    assert [e.id for e in out.updates["evidence"]] == ["ev_1"]
    assert [s.id for s in out.updates["sources"]] == ["src_1"]
    assert out.updates["unresolved_refs"] == ()
    assert out.inputs == ("prop_1",)


def test_resolver_lists_unknown_and_cross_case_refs_as_unresolved():
    p = proposal([claim("clm_a", "ev_nope"), claim("clm_b", "ev_other")])
    out = ReferenceResolver(sweep_case_file=False).run(context(p))
    assert out.updates["unresolved_refs"] == ("ev_nope", "ev_other")
    assert out.updates["evidence"] == out.updates["sources"] == ()
    assert "2 agent reference(s) did not resolve" in out.summary


def test_resolver_resolves_shared_records_and_tool_call_sources():
    tc = ToolCall(id="tc_1", tool="lookup", called_at=T0, status="ok", result_source_ids=("src_1",))
    p = proposal([claim("clm_r", "ev_shared", field="x.rate")], tool_calls=[tc])
    out = ReferenceResolver(sweep_case_file=False).run(context(p))
    assert [s.id for s in out.updates["sources"]] == ["src_1", "src_shared"]
    assert [e.id for e in out.updates["evidence"]] == ["ev_shared"]


def test_resolver_sweeps_the_case_file_but_not_other_cases_or_shared_data():
    p = proposal([claim("clm_a", "ev_nope")])
    out = ReferenceResolver().run(context(p))
    assert [e.id for e in out.updates["evidence"]] == ["ev_1"]  # uncited, but this case's
    assert [s.id for s in out.updates["sources"]] == ["src_1"]
    assert out.updates["unresolved_refs"] == ("ev_nope",)
    assert "plus 1 uncited item(s) from the case file" in out.summary


def test_resolver_counts_cited_evidence_once_when_swept_again():
    p = proposal([claim("clm_a", "ev_1")])
    out = ReferenceResolver().run(context(p))
    assert [e.id for e in out.updates["evidence"]] == ["ev_1"]
    assert "uncited" not in out.summary


def test_resolver_checks_cited_rules_against_the_policy_snapshot():
    p = proposal(cites=["rule_max_x", "rule_unknown"])
    out = ReferenceResolver().run(context(p, rules=[rule()]))
    assert out.updates["unresolved_refs"] == ("rule_unknown",)


def test_resolver_sorts_its_outputs_for_replay():
    p = proposal([claim("clm_b", "ev_shared", field="x.rate"), claim("clm_a", "ev_1")])
    out = ReferenceResolver().run(context(p))
    assert [e.id for e in out.updates["evidence"]] == ["ev_1", "ev_shared"]


def test_resolver_rejects_a_store_that_loses_provenance():
    class BrokenStore:
        def get_source(self, source_id, case_id):
            return None

        def get_evidence(self, evidence_id, case_id):
            return evidence("ev_1")

        def list_evidence(self, case_id):
            return ()

    p = proposal([claim("clm_a", "ev_1")])
    with pytest.raises(StageContractError, match="without its source"):
        ReferenceResolver().run(context(p, BrokenStore()))


# ---------------------------------------------------------------------- verify claims


def test_verifier_records_one_verification_per_claim():
    p = proposal(
        [
            claim("clm_cited", "ev_1"),
            claim("clm_ghost", "ev_nope"),
            claim("clm_sum", derived_from=("clm_cited",), derivation="sum_v1"),
        ]
    )
    out = ClaimVerifier().run(resolved_ctx(p))
    by_claim = {v.claim_id: v for v in out.updates["verifications"]}
    assert set(by_claim) == {"clm_cited", "clm_ghost", "clm_sum"}
    cited = by_claim["clm_cited"]  # no pack: "amount: 10" is read by the claim-guided parse
    assert cited.status is VerificationStatus.SUPPORTED
    assert cited.method == "claim_guided_parse"
    assert [q.quote for q in cited.citations] == ["10"]
    assert cited.checked_evidence_ids == ("ev_1",)
    assert by_claim["clm_ghost"].reason is UnsupportedReason.NO_RESOLVABLE_CITATION
    assert by_claim["clm_ghost"].checked_evidence_ids == ()
    assert by_claim["clm_sum"].reason is UnsupportedReason.DERIVATION_UNKNOWN
    assert "No declared derivation" in by_claim["clm_sum"].explanation
    assert out.inputs == ("clm_cited", "ev_1", "clm_ghost", "clm_sum")


def test_verifier_checks_only_the_citations_that_resolved():
    p = proposal([claim("clm_a", "ev_1", "ev_nope")])
    (v,) = ClaimVerifier().run(resolved_ctx(p)).updates["verifications"]
    assert v.status is VerificationStatus.SUPPORTED
    assert v.checked_evidence_ids == ("ev_1",)


def test_verification_ids_are_deterministic():
    p = proposal([claim("clm_a", "ev_1")])
    a = ClaimVerifier().run(resolved_ctx(p)).updates["verifications"]
    b = ClaimVerifier().run(resolved_ctx(p)).updates["verifications"]
    assert a == b
    assert a[0].id.startswith("cv_")


# ---------------------------------------------------------------------- conflicts, policy, missing


def test_conflicts_without_competing_readings_finds_none_and_says_what_it_compared():
    out = ConflictDetector().run(context(proposal()))
    assert out.updates == {"conflicts": ()}
    assert "0 field(s) with more than one reading" in out.summary
    assert "no conflict" in out.summary


def test_policy_without_rules_records_nothing_and_says_so():
    out = PolicyEvaluator().run(context(proposal()))
    assert out.updates == {"policy_results": ()}
    assert "has no rules" in out.summary


def test_policy_on_an_unestablished_field_is_not_evaluable_with_its_on_missing_effect():
    rules = [rule("rule_a"), rule("rule_b", on_missing="flag")]
    out = PolicyEvaluator().run(context(proposal(), rules=rules))
    results = out.updates["policy_results"]
    assert [r.rule_id for r in results] == ["rule_a", "rule_b"]
    assert all(r.status is PolicyStatus.NOT_EVALUABLE for r in results)
    assert [r.effect for r in results] == [RuleEffect.ESCALATE, RuleEffect.FLAG]
    assert out.inputs == ("rule_a", "rule_b")
    assert "2 not_evaluable" in out.summary


def test_completeness_lists_what_the_rules_could_not_find():
    rules = [rule("rule_a")]
    ctx = context(proposal(), rules=rules)
    ctx = replace(ctx, **PolicyEvaluator().run(ctx).updates)
    out = CompletenessChecker().run(ctx)
    (item,) = out.updates["missing_info"]
    assert (item.field, item.reason.value, item.required_by) == ("x.amount", "absent", ("rule_a",))
    assert item.rank == 1 and item.unblocks
    assert "1. x.amount (absent)" in out.summary
    assert "alone would clear every finding blocker" in out.summary


def test_completeness_with_nothing_missing_says_so():
    out = CompletenessChecker().run(context(proposal()))
    assert out.updates == {"missing_info": ()}
    assert "nothing is missing" in out.summary


# ---------------------------------------------------------------------- confidence


def test_confidence_of_a_proposal_without_claims_is_zero_and_uncalibrated():
    out = EvidenceConfidence().run(context(proposal()))
    c = out.updates["confidence"]
    assert c.overall == 0.0
    assert c.below_threshold
    assert c.method == "evidence_product_v1"
    assert c.calibration.value == "uncalibrated" and not c.is_probability
    assert [comp.name for comp in c.components] == [
        "claim_support",
        "source_reliability",
        "conflict",
        "completeness",
        "policy_flags",
    ]
    assert "uncalibrated" in out.summary and "below the escalation threshold" in out.summary


def test_confidence_threshold_is_configurable_without_a_policy_pack():
    c = EvidenceConfidence(escalation_threshold=0.8).run(context(proposal())).updates["confidence"]
    assert c.escalation_threshold == 0.8


# ---------------------------------------------------------------------- decide


def test_decider_escalates_when_anything_blocks():
    p = proposal([claim("clm_a", "ev_nope")])
    ctx = context(p, confidence=confident(), unresolved_refs=("ev_nope",))
    out = VerdictEngine().run(ctx)
    v = out.updates["verdict"]
    assert v.code is VerdictCode.ESCALATE_TO_HUMAN
    assert [b.key for b in v.blockers] == [("unresolved_reference", "ev_nope")]
    assert "Needs a person: unresolved_reference ev_nope." in v.rationale.text
    assert v.rationale.cited_ids == ()  # never cites an id that does not resolve


def test_decider_escalates_on_low_confidence():
    low = EvidenceConfidence().run(context(proposal())).updates["confidence"]
    ctx = context(proposal(), confidence=low)
    v = VerdictEngine().run(ctx).updates["verdict"]
    assert v.code is VerdictCode.ESCALATE_TO_HUMAN
    assert [b.code for b in v.blockers] == [BlockerCode.LOW_CONFIDENCE]


@pytest.mark.parametrize("proposed", ["approve", "deny"])
def test_decider_keeps_the_proposed_decision_without_blockers(proposed):
    ctx = context(proposal(decision=proposed), confidence=confident())
    v = VerdictEngine().run(ctx).updates["verdict"]
    assert v.code is VerdictCode.ALLOW
    assert v.blockers == ()
    assert "No blockers and no warnings." in v.rationale.text
    assert v.rationale.text.endswith("Confidence 0.90 (uncalibrated; threshold 0.50).")


def test_decider_takes_every_finding_as_input():
    p = proposal([claim("clm_a", "ev_1")])
    ctx = resolved_ctx(p)
    ctx = replace(ctx, **ClaimVerifier().run(ctx).updates, confidence=confident())
    out = VerdictEngine().run(ctx)
    assert out.inputs == ("prop_1", ctx.verifications[0].id)


def test_decider_needs_confidence():
    with pytest.raises(StageContractError, match="confidence"):
        VerdictEngine().run(context(proposal()))


# ---------------------------------------------------------------------- trace


def test_trace_assembler_needs_a_verdict():
    with pytest.raises(StageContractError, match="no decide stage ran"):
        TraceAssembler().run(stored(context(proposal())))


def test_trace_assembler_reads_the_store_not_the_context():
    """A context whose inputs were never stored can't be assembled."""
    with pytest.raises(StageContractError, match="inputs were not stored"):
        TraceAssembler().run(context(proposal()))


def test_trace_assembler_records_run_times_from_the_clock():
    p = proposal()
    real = EvidenceConfidence(escalation_threshold=0.0).run(context(p)).updates["confidence"]
    ctx = context(p, confidence=real)
    later = T0 + timedelta(seconds=2)
    ctx = replace(ctx, clock=lambda: later, **VerdictEngine().run(ctx).updates)
    decide = AuditStep(
        id="step_1", order=1, kind=StepKind.DECIDE, summary="d", outputs=(ctx.verdict.id,)
    )
    trace = TraceAssembler().run(stored(replace(ctx, steps=(decide,)))).updates["trace"]
    assert (trace.run.started_at, trace.run.finished_at) == (T0, later)
    assert trace.prediction is None
