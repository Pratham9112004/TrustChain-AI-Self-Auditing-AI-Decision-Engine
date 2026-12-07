"""The Phase 9 domain plugins: case-file adapters, packs, priors, outcome adapters.

Each domain is read through the shared auditor: the case-file adapter's excerpts must
re-read from the raw records, and the verification pack must turn them into the
observations the policy pack's rules read.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from core.contracts import Decision, OutcomeReport, Task
from core.engine import InMemoryEvidenceStore
from core.evidence.reliability import SourceRegistry
from core.feedback import ContentJudge, OutcomeAdapterError
from core.policy.pack import PolicyRegistry
from core.verification.pack import PackRegistry
from demos.phase9.common import PLUGINS, CaseFile
from demos.phase9_domains import kits, shared_pipeline
from plugins.adapters.support_case import RetrievedPassage, SupportCaseAdapter
from plugins.outcomes import (
    AnswerFeedbackAdapter,
    ChangeOutcomeAdapter,
    RefundResolutionAdapter,
)

T = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
KITS = {k.name: k for k in kits(degrade_at=150)}
TASKS = {"refund": "refund_request", "code_review": "code_change_review",
         "support_qa": "support_answer"}  # fmt: skip


@pytest.fixture(scope="module")
def traces():
    """One audited case per domain (a case with every source present)."""
    store = InMemoryEvidenceStore()
    pipeline = shared_pipeline(store, lambda: T)
    out = {}
    for name, kit in KITS.items():
        case = next(
            c
            for c in map(kit.case, range(100))
            if c.index % 5 != 4
            and (name != "support_qa" or (c.manual_months and c.forum_months and c.catalog))
        )
        extractions = kit.ingest(case, T)
        for x in extractions:
            store.ingest(x)  # re-checks the raw hash and every span
        sources = [x.source for x in extractions]
        evidence = [e for x in extractions for e in x.evidence]
        proposal = kit.agent_for(case).propose(
            Task(kind=kit.task_kind, case_id=case.case_id), sources, evidence, T
        )
        out[name] = (case, pipeline.audit(proposal).trace)
    return out


# ---------------------------------------------------------------------- packs and priors


@pytest.mark.parametrize("name", sorted(TASKS))
def test_each_domain_has_one_pack_of_each_kind(name):
    kind = TASKS[name]
    policy = PolicyRegistry.from_dir(PLUGINS / "policy_packs").for_task(kind)
    pack = PackRegistry.from_dir(PLUGINS / "verification_packs").for_task(kind)
    assert policy is not None and policy.pack == name
    assert pack is not None and pack.pack == name
    assert all(r.id.startswith(f"rule_{name}.") for r in policy.rules)
    assert {r.kind for r in policy.rules} >= {"required_evidence", "forbidden", "threshold"}
    # every field a rule reads is declared in the verification pack
    assert {f for r in policy.rules for f in r.reads} <= set(pack.fields)
    priors = SourceRegistry.from_yaml(PLUGINS / "source_priors" / f"{name}.yaml")
    assert {p.source_type for p in priors.priors} == set(pack.sources)


@pytest.mark.parametrize("name", sorted(TASKS))
def test_the_case_file_is_read_through_the_pack(name, traces):
    _case, trace = traces[name]
    pack = PackRegistry.from_dir(PLUGINS / "verification_packs").for_task(TASKS[name])
    types = {s.source_type for s in trace.sources}
    assert types <= set(pack.sources)
    observed = {o.field for o in trace.observations}
    policy = PolicyRegistry.from_dir(PLUGINS / "policy_packs").for_task(TASKS[name])
    assert {f for r in policy.rules for f in r.reads} <= observed
    assert not trace.unresolved_refs
    assert all(v.status.value == "supported" for v in trace.verifications)


def test_refund_observations_come_from_each_source(traces):
    _case, trace = traces["refund"]
    by_field = {}
    types = {s.id: s.source_type for s in trace.sources}
    ev = {e.id: e for e in trace.evidence}
    for o in trace.observations:
        for e in o.evidence_ids:
            by_field.setdefault(o.field, set()).add(types[ev[e].provenance.source_id])
    assert by_field["refund.amount"] == {"db.orders", "customer_form"}
    assert by_field["shipment.delivered"] == {"api.carrier", "customer_form"}
    assert by_field["customer.refunds_90d"] == {"api.risk"}


def test_code_review_derivation_is_recomputed(traces):
    case, trace = traces["code_review"]
    derived = [o for o in trace.observations if o.field == "change.lines_changed"]
    assert [o.value for o in derived] == [case.truth.lines_changed]
    assert derived[0].derivation == "lines_changed_v1"


def test_support_passages_keep_their_document(traces):
    case, trace = traces["support_qa"]
    manual = next(s for s in trace.sources if s.source_type == "kb.manual")
    assert manual.issuer.startswith(case.product.sku)
    warranty = {o.value for o in trace.observations if o.field == "product.warranty_months"}
    assert case.manual_months in warranty and case.forum_months in warranty


def test_support_adapter_without_catalog():
    a = SupportCaseAdapter()
    out = a.extract(
        case_id="Q-1",
        received_at=T,
        passages=[RetrievedPassage("forum", "f-1", "the warranty is 24 months\n", uri="u")],
    )
    assert [x.source.source_type for x in out] == ["kb.forum"]
    assert out[0].source.uri == "u"


def test_case_file_lookups():
    kit = KITS["refund"]
    xs = kit.ingest(kit.case(0), T)
    f = CaseFile([x.source for x in xs], [e for x in xs for e in x.evidence])
    assert f.has("api.carrier") and not f.has("api.nope")
    assert f.value(f.at("db.orders", "/amount")) == kit.case(0).truth.amount
    assert f.at("db.orders", "/nope") is None and f.value(None) is None
    assert f.line("customer_form", "Reason:") is not None
    assert f.line("customer_form", "Nope:") is None
    assert f.containing("customer_form", "refund") is not None
    assert f.containing("api.carrier", "zzz") is None


# ---------------------------------------------------------------------- outcome adapters


def _report(trace, adapter, payload):
    return OutcomeReport(trace_id=trace.trace_id, adapter=adapter, payload=payload,
                         observed_at=T, reported_by="tester")  # fmt: skip


def _with(trace, decision, claims=None):
    update = {"proposed_decision": Decision(decision)}
    if claims is not None:
        update["claims"] = claims
    return trace.proposal.model_copy(update=update)


@pytest.mark.parametrize(
    ("decision", "due", "correct"),
    [("approve", True, True), ("approve", False, False), ("deny", False, True),
     ("deny", True, False), ("escalate_to_human", True, None)],
)  # fmt: skip
def test_refund_resolution(traces, decision, due, correct):
    _, trace = traces["refund"]
    a = RefundResolutionAdapter()
    o = a.outcome(_report(trace, a.name, {"refund_due": due}), trace)
    assert (o.target, o.actual) == ("refund.due", due)
    assert a.judge(trace.model_copy(update={"proposal": _with(trace, decision)}), o) is correct
    assert not isinstance(a, ContentJudge)


@pytest.mark.parametrize(
    ("decision", "bad", "correct"),
    [("approve", False, True), ("approve", True, False), ("deny", True, True),
     ("deny", False, False), ("escalate_to_human", True, None)],
)  # fmt: skip
def test_change_outcome(traces, decision, bad, correct):
    _, trace = traces["code_review"]
    a = ChangeOutcomeAdapter()
    o = a.outcome(_report(trace, a.name, {"bad_change": bad, "revealed_facts": {"x.y": 1}}), trace)
    assert (o.target, o.actual, o.revealed_facts) == ("change.bad", bad, {"x.y": 1})
    assert a.judge(trace.model_copy(update={"proposal": _with(trace, decision)}), o) is correct


@pytest.mark.parametrize(
    ("adapter", "payload"),
    [(RefundResolutionAdapter(), {"refund_due": "yes"}),
     (ChangeOutcomeAdapter(), {"bad_change": True, "extra": 1}),
     (AnswerFeedbackAdapter(), {}),
     (AnswerFeedbackAdapter(), {"revealed_facts": {"Bad Key": 1}})],
)  # fmt: skip
def test_bad_payloads_are_refused(traces, adapter, payload):
    _, trace = traces["refund"]
    with pytest.raises(OutcomeAdapterError):
        adapter.outcome(_report(trace, adapter.name, payload), trace)


def test_an_answer_is_judged_by_what_it_says(traces):
    case, trace = traces["support_qa"]
    a = AnswerFeedbackAdapter()
    assert isinstance(a, ContentJudge)
    true = case.product.warranty_months
    o = a.outcome(_report(trace, a.name, {"revealed_facts": {"product.warranty_months": true}}),
                  trace)  # fmt: skip
    assert (o.target, o.actual) == ("product.warranty_months", true)
    warranty = next(c for c in trace.proposal.claims if c.field == "product.warranty_months")
    right = warranty.model_copy(update={"value": true})
    wrong = warranty.model_copy(update={"value": true + 12})
    other = [c for c in trace.proposal.claims if c.field != "product.warranty_months"]
    assert a.judge_proposal(_with(trace, "approve", (right, *other)), o) is True
    assert a.judge_proposal(_with(trace, "approve", (wrong, *other)), o) is False
    assert a.judge_proposal(_with(trace, "approve", tuple(other)), o) is None  # says nothing
    assert a.judge_proposal(_with(trace, "escalate_to_human"), o) is None
    # a bare decision cannot be judged: the same "approve" can be right or wrong
    assert a.judge_decision(Decision.APPROVE, o) is None
    assert a.judge(trace, o) is (warranty.value == true)
    # an outcome that does not reveal the warranty judges nothing
    blind = a.outcome(_report(trace, a.name, {"revealed_facts": {"x.y": 1}}), trace)
    assert blind.actual is None and a.judge(trace, blind) is None
    # a non-numeric value is compared as is
    text = warranty.model_copy(update={"value": "two years"})
    assert a.judge_proposal(_with(trace, "approve", (text,)), o) is False
