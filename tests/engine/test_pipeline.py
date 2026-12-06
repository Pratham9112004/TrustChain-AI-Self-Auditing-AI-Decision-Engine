"""AuditPipeline: ordering and ownership rules, the reasoning path, replay, versions."""

from __future__ import annotations

from typing import ClassVar

import pytest
from pydantic import ValidationError

from core.contracts import AuditTrace, StepKind, VerdictCode
from core.engine import (
    AuditPipeline,
    PipelineConfigError,
    StageContractError,
    StageOutput,
    check_stages,
    component_versions,
    default_pipeline,
)
from core.engine.stages import (
    ClaimVerifier,
    EvidenceConfidence,
    ReferenceResolver,
    TraceAssembler,
    VerdictEngine,
    default_stages,
)
from core.evidence.reliability import SourceRegistry
from core.policy.pack import PolicyPack, PolicyRegistry
from tests.engine.builders import (
    T0,
    claim,
    evidence,
    fixed_clock,
    pipeline,
    proposal,
    rule,
    source,
    standard_store,
)

STAGE_ORDER = [
    StepKind.RESOLVE_REFERENCES,
    StepKind.OBSERVE,
    StepKind.VERIFY_CLAIMS,
    StepKind.DETECT_OMISSIONS,
    StepKind.DETECT_CONFLICTS,
    StepKind.EVALUATE_POLICY,
    StepKind.CHECK_COMPLETENESS,
    StepKind.ASSESS_CONFIDENCE,
    StepKind.DECIDE,
]


def mixed_proposal():
    return proposal([claim("clm_a", "ev_1"), claim("clm_b", "ev_nope", field="x.owner")])


# ---------------------------------------------------------------------- the skeleton end to end


def test_default_pipeline_produces_a_valid_escalation():
    result = pipeline().audit(mixed_proposal())
    t = result.trace
    assert isinstance(t, AuditTrace)  # built => every integrity check passed
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN
    assert result.requires_human
    assert {b.key for b in t.verdict.blockers} == {
        ("unresolved_reference", "ev_nope"),
        ("low_confidence", None),
    }
    assert t.unresolved_refs == ("ev_nope",)
    assert [e.id for e in t.evidence] == ["ev_1"]
    assert t.observations == t.conflicts == t.policy_results == t.missing_info == ()


def test_steps_follow_the_fixed_order_and_decide_is_last():
    steps = pipeline().audit(mixed_proposal()).trace.steps
    assert [s.kind for s in steps] == STAGE_ORDER
    assert [s.order for s in steps] == list(range(1, len(STAGE_ORDER) + 1))
    assert steps[-1].outputs == (pipeline().audit(mixed_proposal()).trace.verdict.id,)


def test_step_outputs_are_exactly_what_each_stage_produced():
    t = pipeline().audit(mixed_proposal()).trace
    by_kind = {s.kind: s for s in t.steps}
    resolve = by_kind[StepKind.RESOLVE_REFERENCES]
    assert resolve.outputs == ("src_1", "ev_1")  # unresolved refs are not outputs
    assert by_kind[StepKind.VERIFY_CLAIMS].outputs == tuple(v.id for v in t.verifications)
    assert by_kind[StepKind.ASSESS_CONFIDENCE].outputs == ()  # confidence is not a node


def test_a_proposal_without_claims_or_evidence_still_gets_a_trace():
    result = pipeline().audit(proposal())
    assert result.trace.verifications == ()
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN


def test_policy_rules_are_snapshotted_and_cited_rules_resolve():
    p = proposal([claim("clm_a", "ev_1")], cites=["rule_max_x"])
    t = pipeline(rules=[rule()]).audit(p).trace
    assert [r.id for r in t.policy_rules] == ["rule_max_x"]
    assert t.unresolved_refs == ()
    # the claim x.amount = 10 is SUPPORTED by "amount: 10", so the rule (<= 100) passes on it
    (pr,) = t.policy_results
    assert (pr.status.value, pr.claim_ids, pr.evidence_ids) == ("pass", ("clm_a",), ("ev_1",))
    assert t.missing_info == ()


def test_a_rule_on_an_unestablished_field_escalates_and_leaves_a_missing_item():
    p = proposal([claim("clm_a", "ev_1", field="x.other")])
    t = pipeline(rules=[rule()]).audit(p).trace
    (pr,) = t.policy_results
    (mi,) = t.missing_info
    assert pr.status.value == "not_evaluable"
    assert (mi.field, mi.reason.value, mi.required_by) == ("x.amount", "absent", ("rule_max_x",))
    keys = {b.key for b in t.verdict.blockers}
    assert {("policy_not_evaluable", pr.id), ("blocking_missing_info", mi.id)} <= keys


# ---------------------------------------------------------------------- replay


def test_same_inputs_give_the_same_replay_view_but_a_new_run():
    a = pipeline().audit(mixed_proposal()).trace
    b = pipeline().audit(mixed_proposal()).trace
    assert a.replay_view() == b.replay_view()
    assert a.trace_id == b.trace_id
    assert a.run.run_id != b.run.run_id


def test_trace_id_changes_when_inputs_change():
    base = pipeline().audit(mixed_proposal()).trace_id
    with_rule = pipeline(rules=[rule()]).audit(mixed_proposal()).trace_id
    s = standard_store()
    s.add_source(source("src_late"))
    s.add_evidence(evidence("ev_nope", "src_late"))  # now the citation resolves
    with_evidence = pipeline(s).audit(mixed_proposal()).trace_id
    assert len({base, with_rule, with_evidence}) == 3


def test_run_times_come_from_the_injected_clock():
    t = pipeline().audit(proposal()).trace
    assert t.run.started_at == t.run.finished_at == T0


# ---------------------------------------------------------------------- component versions


def test_component_versions_name_the_stages():
    v = pipeline().component_versions
    assert v.verifier == "layered_verifier@1.0.0"
    assert v.confidence == "evidence_confidence@1.0.0"
    assert v.policy_pack == "none@0.0.0"
    assert v.auditor.startswith("0.1.0+")


def test_any_stage_version_change_changes_the_auditor_version():
    class NewerVerifier(ClaimVerifier):
        version: ClassVar[str] = "1.0.1"

    stages = default_stages()
    before = component_versions(stages, "p@1").auditor
    stages[2] = NewerVerifier()
    after = component_versions(stages, "p@1")
    assert after.auditor != before
    assert after.verifier == "layered_verifier@1.0.1"


def test_missing_components_are_named_none():
    v = component_versions([ReferenceResolver(), TraceAssembler()], "p@1")
    assert v.verifier == v.confidence == "none"


# ---------------------------------------------------------------------- pipeline rules


class Stage:
    """Configurable fake stage for rule tests."""

    name: ClassVar[str] = "fake"
    version: ClassVar[str] = "0"

    def __init__(self, kind, writes=(), updates=None):
        self.step_kind = kind
        self.writes = frozenset(writes)
        self._updates = updates or {}

    def run(self, ctx):
        return StageOutput(summary="fake", updates=self._updates)


def decide():
    return VerdictEngine()


def trace():
    return TraceAssembler()


@pytest.mark.parametrize(
    ("stages", "message"),
    [
        ([], "at least"),
        ([Stage(StepKind.OBSERVE, ["nonsense"]), decide(), trace()], "unknown slots"),
        ([Stage(StepKind.OBSERVE, ["verdict"]), decide(), trace()], "written by both"),
        ([decide(), Stage(StepKind.OBSERVE)], "last stage must be the trace"),
        ([decide(), Stage(None)], "last stage must be the trace"),
        ([Stage(None), decide(), trace()], "only the last stage"),
        ([decide(), Stage(StepKind.OBSERVE), trace()], "StepKind order"),
        ([Stage(StepKind.OBSERVE), Stage(StepKind.OBSERVE), decide(), trace()], "StepKind order"),
        ([Stage(StepKind.OBSERVE), trace()], "no decide stage"),
    ],
)
def test_misconfigured_pipelines_are_rejected_when_built(stages, message):
    with pytest.raises(PipelineConfigError, match=message):
        check_stages(stages)
    if stages:
        with pytest.raises(PipelineConfigError, match=message):
            AuditPipeline(stages, standard_store())


def test_a_stage_cannot_return_undeclared_artifacts():
    sneaky = Stage(StepKind.RESOLVE_REFERENCES, updates={"verdict": None})
    p = AuditPipeline([sneaky, EvidenceConfidence(), decide(), trace()], standard_store())
    with pytest.raises(StageContractError, match="undeclared slots"):
        p.audit(proposal())


def test_the_last_stage_must_actually_produce_a_trace():
    lazy = Stage(None, writes=["trace"])
    p = AuditPipeline([EvidenceConfidence(), decide(), lazy], standard_store())
    with pytest.raises(StageContractError, match="did not produce a trace"):
        p.audit(proposal())


def test_an_inconsistent_stage_fails_the_audit_instead_of_emitting_a_bad_trace():
    class ForgetfulVerifier(ClaimVerifier):
        def run(self, ctx):
            out = super().run(ctx)
            return StageOutput(
                summary=out.summary, updates={"verifications": out.updates["verifications"][1:]}
            )

    stages = default_stages()
    stages[2] = ForgetfulVerifier()
    p = AuditPipeline(stages, standard_store(), clock=fixed_clock)
    with pytest.raises(ValidationError, match="has 0 verifications"):
        p.audit(mixed_proposal())


def test_stages_property_exposes_the_order():
    assert [s.step_kind for s in pipeline().stages] == [*STAGE_ORDER, None]


# ---------------------------------------------------------------------- policy packs and priors


def _registry(kind: str = "demo") -> PolicyRegistry:
    pack = PolicyPack.from_mapping(
        {
            "pack": "t",
            "task_kinds": [kind],
            "rules": [rule("rule_t.max_x").model_dump(mode="json")],
        }
    )
    return PolicyRegistry([pack])


def test_a_policy_registry_and_fixed_rules_are_exclusive():
    with pytest.raises(PipelineConfigError, match="either a policy registry or fixed"):
        default_pipeline(standard_store(), policy_rules=(rule(),), policies=_registry())


def test_the_policy_pack_is_chosen_by_task_kind():
    registry = _registry()
    p = default_pipeline(standard_store(), policies=registry, clock=fixed_clock)
    t = p.audit(proposal([claim("clm_a", "ev_1")])).trace
    assert t.component_versions.policy_pack == registry.for_task("demo").version
    assert [r.id for r in t.policy_rules] == ["rule_t.max_x"]
    assert p.component_versions.policy_pack == "none@0.0.0"  # until a task picks a pack


def test_a_task_kind_without_a_policy_pack_has_no_rules():
    p = default_pipeline(standard_store(), policies=_registry("other"), clock=fixed_clock)
    t = p.audit(proposal([claim("clm_a", "ev_1")])).trace
    assert t.component_versions.policy_pack == "none@0.0.0"
    assert t.policy_rules == t.policy_results == ()


def test_the_source_priors_are_always_versioned():
    assert pipeline().component_versions.source_priors == SourceRegistry().version
    priors = SourceRegistry.from_mapping({"priors": {"receipt": {"alpha": 8, "beta": 2}}})
    p = default_pipeline(standard_store(), reliability=priors, clock=fixed_clock)
    assert p.component_versions.source_priors == priors.version != SourceRegistry().version
    assert p.audit(proposal()).trace.component_versions.source_priors == priors.version
