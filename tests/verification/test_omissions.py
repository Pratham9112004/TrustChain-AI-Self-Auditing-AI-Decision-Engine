"""Layer 3: material facts in the case file that the agent left out (ADR-023)."""

from __future__ import annotations

from copy import deepcopy

from core.contracts import BlockerCode, Claim, StepKind, VerdictCode
from core.graph import build_graph
from core.verification.omissions import detect_omissions
from tests.verification.builders import COMPONENT, PACKS, QUOTE, RECORDS, audit, case, clm, total

EXIT_FEE = QUOTE.replace(
    "Support fee: 32.50 EUR\n", "Support fee: 32.50 EUR\nExit fee: 18.00 EUR\n"
)


def records(*, exit_fee: bool = False, decision: str = "approved"):
    out = deepcopy(RECORDS)
    if exit_fee:
        out[0]["text"] = EXIT_FEE
    out[2]["body"]["decision"] = decision
    return out


def amount_claim():
    return clm("clm_amount", "quote.total", 412.5, total())


def test_a_clean_case_has_no_omissions():
    t = audit(case(amount_claim(), records=records())).trace
    assert t.omissions == ()
    step = next(s for s in t.steps if s.kind is StepKind.DETECT_OMISSIONS)
    assert step.summary == (
        "Checked 2 material field(s) against the agent's claims: nothing material was left out."
    )


def test_an_always_material_field_the_agent_left_out_is_an_omission_and_blocks():
    result = audit(case(amount_claim(), records=records(exit_fee=True)))
    t = result.trace
    (om,) = t.omissions
    assert (om.field, om.condition) == ("quote.exit_fee", "always material")
    (obs_id,) = om.observation_ids
    assert next(o for o in t.observations if o.id == obs_id).value == 18.0
    assert ("material_omission", om.id) in {b.key for b in t.verdict.blockers}
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN


def test_a_conditionally_material_field_counts_only_when_the_condition_holds():
    t = audit(case(amount_claim(), records=records(decision="rejected"))).trace
    (om,) = t.omissions
    assert (om.field, om.condition) == ("review.approved", "value == False")
    assert "makes no claim about it" in om.description
    approved = audit(case(amount_claim(), records=records(decision="approved"))).trace
    assert approved.omissions == ()


def test_claiming_the_field_is_not_an_omission_even_if_the_claim_is_wrong():
    """A wrong claim about it is a contradiction, not an omission."""
    claim = clm("clm_bar", "quote.exit_fee", 0.0, {"record": "quote", "contains": "Exit fee"})
    t = audit(case(amount_claim(), claim, records=records(exit_fee=True))).trace
    assert t.omissions == ()
    assert t.verification_of("clm_bar").status.value == "contradicted"


def test_several_omissions_are_one_per_field_in_field_order():
    t = audit(case(amount_claim(), records=records(exit_fee=True, decision="denied"))).trace
    assert [o.field for o in t.omissions] == ["quote.exit_fee", "review.approved"]
    step = next(s for s in t.steps if s.kind is StepKind.DETECT_OMISSIONS)
    assert "2 omitted (quote.exit_fee, review.approved)" in step.summary
    assert set(step.inputs) == {o for om in t.omissions for o in om.observation_ids}
    codes = [b.code for b in t.verdict.blockers]
    assert codes.count(BlockerCode.MATERIAL_OMISSION) == 2


def test_omissions_appear_in_the_evidence_graph():
    t = audit(case(amount_claim(), records=records(exit_fee=True))).trace
    (om,) = t.omissions
    g = build_graph(t)
    assert g.nodes[om.id]["node_type"] == "finding" and g.nodes[om.id]["owner"] == "auditor"
    (obs_id,) = om.observation_ids
    assert g.has_edge(om.id, obs_id, "based_on")
    assert g.has_edge(t.verdict.id, om.id, "blocked_by")


def test_without_a_pack_omissions_are_not_checked():
    t = audit(case(amount_claim(), records=records(exit_fee=True)), packs=None).trace
    assert t.omissions == ()
    step = next(s for s in t.steps if s.kind is StepKind.DETECT_OMISSIONS)
    assert "omissions were not checked" in step.summary


def test_detect_omissions_ignores_fields_the_pack_does_not_declare():
    stray = Claim(id="obs_x", field="other.field", value=1, evidence_ids=("ev_1",))
    assert detect_omissions(COMPONENT, [], [stray], "0" * 64) == ()


def test_the_service_pack_flags_a_hidden_incident():
    service = PACKS.for_task("select_service")
    obs = Claim(id="obs_d", field="registry.has_incident", value=True, evidence_ids=("ev_1",))
    ok = Claim(id="obs_b", field="registry.end_of_life", value=False, evidence_ids=("ev_1",))
    (om,) = detect_omissions(service, [], [obs, ok], "0" * 64)
    assert om.field == "registry.has_incident"
