"""The confidence stage inside the pipeline: configuration, priors and samples end to end."""

from __future__ import annotations

from typing import Any

import pytest

from core.contracts import AuditTrace, BlockerCode, Decision, SampleMismatchError, VerdictCode
from core.engine import default_pipeline
from core.evidence.reliability import SourceRegistry
from core.policy.pack import PolicyPack, PolicyRegistry
from tests.engine.builders import claim, fixed_clock, proposal, rule, standard_store


def policies(**confidence: Any) -> PolicyRegistry:
    pack: dict[str, Any] = {
        "pack": "t",
        "task_kinds": ["demo"],
        "rules": [rule("rule_t.max_x").model_dump(mode="json")],
    }
    if confidence:
        pack["confidence"] = confidence
    return PolicyRegistry([PolicyPack.from_mapping(pack)])


def audit(p=None, samples=(), **kw):
    pipe = default_pipeline(standard_store(), clock=fixed_clock, **kw)
    return pipe.audit(p or proposal([claim("clm_a", "ev_1")]), samples)


def conf(result):
    return result.trace.verdict.confidence


def comp(result, name):
    return next(c for c in conf(result).components if c.name == name)


def test_the_breakdown_is_in_the_trace_json():
    result = audit()
    stored = AuditTrace.model_validate_json(result.trace.model_dump_json())
    assert stored.verdict.confidence == conf(result)
    assert conf(result).method == "evidence_product_v1"
    assert conf(result).calibration.value == "uncalibrated"
    step = next(s for s in result.trace.steps if s.kind.value == "assess_confidence")
    assert "uncalibrated" in step.summary and "claim_support 1.00^1" in step.summary
    assert step.inputs == ("src_1",)  # the refs of every component


def test_the_threshold_comes_from_the_policy_pack():
    strict = audit(policies=policies(escalation_threshold=0.9))
    assert conf(strict).escalation_threshold == 0.9
    assert conf(strict).below_threshold  # 0.707 < 0.9
    assert strict.verdict is VerdictCode.ESCALATE_TO_HUMAN
    assert [b.code for b in strict.trace.verdict.blockers] == [BlockerCode.LOW_CONFIDENCE]


def test_the_pack_default_threshold_is_used_without_a_confidence_section():
    assert conf(audit(policies=policies())).escalation_threshold == 0.5


def test_weights_come_from_the_policy_pack():
    reweighed = audit(policies=policies(weights={"source_reliability": 1.0}))
    assert comp(reweighed, "source_reliability").weight == 1.0
    assert conf(reweighed).overall == pytest.approx(0.5, abs=1e-6)  # 0.5 ** 1
    assert conf(reweighed).overall < conf(audit(policies=policies())).overall


def test_declared_priors_raise_confidence_end_to_end():
    """src_1 is a 'record'. With no prior it counts 0.5; declared Beta(9, 1), 0.9."""
    priors = SourceRegistry.from_mapping({"priors": {"record": {"alpha": 9, "beta": 1}}})
    unknown, known = audit(), audit(reliability=priors)
    assert conf(unknown).source_reliability == {"record": 0.5}
    assert conf(known).source_reliability == {"record": 0.9}
    assert comp(known, "source_reliability").value > comp(unknown, "source_reliability").value
    assert conf(known).overall > conf(unknown).overall


def test_an_unsupported_claim_lowers_confidence_end_to_end():
    one = audit()
    two = audit(proposal([claim("clm_a", "ev_1"), claim("clm_b")]))  # clm_b cites nothing
    assert comp(two, "claim_support").value == 0.5
    assert conf(two).overall < conf(one).overall


# ---------------------------------------------------------------------- samples


def rerun(p, decision, i=0):
    return p.model_copy(update={"id": f"prop_s{i}", "proposed_decision": Decision(decision)})


def test_samples_add_agreement_and_enter_the_fingerprint():
    p = proposal([claim("clm_a", "ev_1")])
    plain = audit(p)
    split = audit(p, [rerun(p, "approve", 0), rerun(p, "deny", 1)])
    assert comp(split, "agreement").value == pytest.approx(2 / 3, abs=1e-6)
    assert conf(split).overall < conf(plain).overall
    assert split.trace.input_fingerprint != plain.trace.input_fingerprint
    assert split.trace.trace_id != plain.trace.trace_id
    assert [s.proposal_id for s in split.trace.self_consistency.samples] == ["prop_s0", "prop_s1"]


def test_disagreeing_samples_can_push_a_proposal_below_the_threshold():
    p = proposal([claim("clm_a", "ev_1")])
    result = audit(p, [rerun(p, "deny", i) for i in range(3)])
    assert comp(result, "agreement").value == 0.25
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN
    assert [b.code for b in result.trace.verdict.blockers] == [BlockerCode.LOW_CONFIDENCE]


def test_a_sampled_audit_replays_identically():
    p = proposal([claim("clm_a", "ev_1")])
    samples = [rerun(p, "deny")]
    assert audit(p, samples).trace.replay_view() == audit(p, samples).trace.replay_view()


def test_a_sample_from_another_case_is_refused():
    p = proposal([claim("clm_a", "ev_1")])
    other = proposal([claim("clm_a", "ev_1")], case_id="C-2", pid="prop_s")
    with pytest.raises(SampleMismatchError, match="is about demo/C-2"):
        audit(p, [other])
