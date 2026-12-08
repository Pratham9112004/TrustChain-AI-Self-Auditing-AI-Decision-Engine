"""Lineage to raw evidence, and evidence for/against a claim."""

from __future__ import annotations

import pytest

from core.contracts import CharSpan, Evidence, Provenance, Source, content_hash
from core.evidence import RawContent, SourceRegistry
from core.graph import RawStatus, build_graph, check_raw, claim_ids, evidence_for_against, lineage
from tests.evidence.builders import T0
from tests.graph.builders import GHOST, conflict_trace, example_trace, live_audit


class FakeRaw:
    def __init__(self, text: str, media_type: str = "text/plain") -> None:
        self.content = RawContent(media_type=media_type, text=text)

    def get_raw(self, source_id: str) -> RawContent:
        return self.content


def _source(raw: str) -> Source:
    return Source(
        id="src_1",
        source_type="memo",
        case_id="C-1",
        received_at=T0,
        content_hash=content_hash(raw),
    )


def _evidence(content: str, span: CharSpan | None) -> Evidence:
    return Evidence(
        id="ev_1",
        content=content,
        content_hash=content_hash(content),
        provenance=Provenance(
            source_id="src_1",
            locator="x",
            span=span,
            extraction_method="manual",
            extractor="hand",
            extractor_version="1",
            extracted_at=T0,
        ),
    )


# ---------------------------------------------------------------- lineage


def test_every_live_citation_traces_to_verified_raw_bytes():
    trace, store = live_audit()
    g = build_graph(trace)
    for cid, status in (("clm_total", "unsupported"), ("clm_amount", "supported")):
        lin = lineage(g, cid, raw=store)
        assert lin.author == "agent"
        assert lin.verification == status
        (ev,) = lin.evidence
        assert ev.resolved
        assert ev.source.source.id == ev.evidence.provenance.source_id
        assert ev.raw.status is RawStatus.VERIFIED
        assert ev.raw.excerpt == ev.evidence.content
        assert ev.span is not None


def test_derived_claims_recurse_to_their_inputs():
    trace, store = live_audit()
    lin = lineage(build_graph(trace), "clm_sum", raw=store)
    assert lin.derivation == "sum_v1"
    assert lin.evidence == ()
    assert [p.claim_id for p in lin.inputs] == ["clm_total", "clm_amount"]
    leaves = list(lin.leaves())
    assert len(leaves) == 2
    assert all(leaf.raw.status is RawStatus.VERIFIED for leaf in leaves)


def test_dangling_citations_are_reported():
    trace, store = live_audit()
    lin = lineage(build_graph(trace), "clm_ghost", raw=store)
    (ev,) = lin.evidence
    assert ev.evidence_id == GHOST
    assert not ev.resolved
    assert ev.evidence is None and ev.source is None and ev.raw is None
    assert ev.span is None
    assert lin.verification == "unsupported"


def test_lineage_reports_reliability_priors():
    trace, store = live_audit()
    g = build_graph(trace)
    registry = SourceRegistry.from_mapping({"priors": {"receipt": {"alpha": 8, "beta": 2}}})
    declared = lineage(g, "clm_total", raw=store, registry=registry).evidence[0].source
    assert declared.reliability.prior.mean == pytest.approx(0.8)
    assert not declared.reliability.is_default
    fallback = lineage(g, "clm_amount", raw=store, registry=registry).evidence[0].source
    assert fallback.reliability.is_default
    assert lineage(g, "clm_total").evidence[0].source.reliability is None


def test_without_raw_content_lineage_says_so():
    trace, _ = live_audit()
    lin = lineage(build_graph(trace), "clm_total")
    assert lin.evidence[0].raw.status is RawStatus.RAW_NOT_IN_STORE


def test_observation_lineage_in_the_example():
    lin = lineage(build_graph(example_trace()), "obs_cost_share")
    assert lin.author == "auditor"
    assert lin.verification is None
    assert [p.claim_id for p in lin.inputs] == ["obs_budget_from_billing", "obs_monthly_cost"]
    assert {leaf.evidence_id for leaf in lin.leaves()} == {
        "ev_billing_allocations",
        "ev_registry_cost",
    }


def test_lineage_rejects_non_claims():
    g = build_graph(example_trace())
    with pytest.raises(KeyError, match="clm_nope"):
        lineage(g, "clm_nope")
    with pytest.raises(ValueError, match="not a claim"):
        lineage(g, "ev_requirements_budget")


@pytest.mark.parametrize(
    ("raw", "content", "span", "status"),
    [
        ("Total: 10", "Total: 10", CharSpan(start=0, end=9), RawStatus.VERIFIED),
        ("Total: 10", "Total: 99", CharSpan(start=0, end=9), RawStatus.MISMATCH),
        ("Total: 10", "Total: 10", CharSpan(start=0, end=99), RawStatus.SPAN_ERROR),
        ("Total: 10", "Total: 10", None, RawStatus.NO_SPAN),
    ],
)
def test_check_raw_statuses(raw, content, span, status):
    check = check_raw(_evidence(content, span), _source(raw), FakeRaw(raw))
    assert check.status is status
    assert check.detail


def test_check_raw_detects_raw_content_that_is_not_the_source():
    check = check_raw(
        _evidence("Total: 10", CharSpan(start=0, end=9)),
        _source("Total: 10"),
        FakeRaw("Total: 10, edited"),
    )
    assert check.status is RawStatus.SOURCE_HASH_MISMATCH


# ---------------------------------------------------------------- for / against


def test_for_against_in_the_example():
    g = build_graph(example_trace())
    income = evidence_for_against(g, "clm_budget")
    assert [(x.evidence_id, x.via) for x in income.for_] == [
        ("ev_requirements_budget", "cv_budget")
    ]
    assert [(x.evidence_id, x.via, x.conflict_resolved) for x in income.against] == [
        ("ev_billing_allocations", "cf_budget", False)
    ]
    assert income.cited_unverified == ()  # its only citation is already established
    assert income.for_[0].content == "Annual budget: 96,000.00 USD"

    employment = evidence_for_against(g, "clm_support_tier")
    assert employment.for_ == employment.against == ()
    (ghost,) = employment.cited_unverified
    assert ghost.evidence_id == "ev_vendor_sla_letter"
    assert not ghost.resolved and ghost.content is None


def test_for_against_on_a_live_audit_is_only_citations():
    trace, _ = live_audit()
    fa = evidence_for_against(build_graph(trace), "clm_total")
    assert fa.for_ == fa.against == ()
    assert [x.relation for x in fa.cited_unverified] == ["supported_by"]
    assert fa.cited_unverified[0].via is None


def test_resolved_conflicts_are_flagged_on_the_against_side():
    fa = evidence_for_against(build_graph(conflict_trace()), "clm_x")
    assert [(x.evidence_id, x.conflict_resolved) for x in fa.against] == [("ev_2", True)]
    assert [x.evidence_id for x in fa.for_] == ["ev_1"]


def test_for_against_rejects_non_claims():
    with pytest.raises(ValueError, match="not a claim"):
        evidence_for_against(build_graph(example_trace()), "vd_dec_2026_0042")


def test_claim_ids_lists_agent_claims_first():
    ids = claim_ids(build_graph(example_trace()))
    assert ids[:3] == ("clm_budget", "clm_monthly_cost", "clm_support_tier")
    assert all(i.startswith("obs_") for i in ids[3:])
    assert len(ids) == 8
