"""IDs (ADR-003) and canonical hashing."""

from __future__ import annotations

import pytest
from pydantic import TypeAdapter, ValidationError

from core.contracts import IdPrefix, canonical_json, content_hash, kind_of, make_id
from core.contracts.ids import (
    AGENT_PREFIXES,
    AUDITOR_PREFIXES,
    GRAPH_NODE_PREFIXES,
    STORE_PREFIXES,
    AgentClaimId,
    ClaimId,
    EvidenceId,
    GraphNodeId,
)


def test_make_id_is_deterministic_and_content_derived():
    a = make_id(IdPrefix.OBSERVATION, "case-1", "ev_1", "x.amount")
    assert a == make_id(IdPrefix.OBSERVATION, "case-1", "ev_1", "x.amount")
    assert a != make_id(IdPrefix.OBSERVATION, "case-1", "ev_2", "x.amount")
    assert a.startswith("obs_") and len(a) == len("obs_") + 16


def test_make_id_output_passes_its_own_type():
    TypeAdapter(EvidenceId).validate_python(make_id(IdPrefix.EVIDENCE, {"k": [1, 2]}))


def test_make_id_needs_content():
    with pytest.raises(ValueError, match="at least one content part"):
        make_id(IdPrefix.TRACE)


def test_kind_of():
    assert kind_of("rule_service.max_cost_share") is IdPrefix.RULE
    assert kind_of("clm_budget") is IdPrefix.AGENT_CLAIM
    with pytest.raises(ValueError, match="not a prefixed id"):
        kind_of("Income")
    with pytest.raises(ValueError):
        kind_of("zzz_unknown")


@pytest.mark.parametrize(
    ("type_", "good", "bad"),
    [
        (EvidenceId, "ev_paystub", "clm_paystub"),
        (AgentClaimId, "clm_x", "obs_x"),
        (ClaimId, "obs_x", "cv_x"),
        (GraphNodeId, "vd_1", "trc_1"),
    ],
)
def test_id_types_accept_only_their_prefixes(type_, good, bad):
    adapter = TypeAdapter(type_)
    adapter.validate_python(good)
    with pytest.raises(ValidationError):
        adapter.validate_python(bad)


@pytest.mark.parametrize("bad", ["ev_", "ev_Upper", "ev_-x", "ev_" + "a" * 65, "ev x"])
def test_malformed_bodies_are_rejected(bad):
    with pytest.raises(ValidationError):
        TypeAdapter(EvidenceId).validate_python(bad)


def test_ownership_groups_partition_the_graph():
    groups = [STORE_PREFIXES, AGENT_PREFIXES, AUDITOR_PREFIXES, {IdPrefix.RULE}]
    assert set().union(*groups) == set(GRAPH_NODE_PREFIXES)
    assert sum(len(g) for g in groups) == len(GRAPH_NODE_PREFIXES)
    for record in (IdPrefix.TRACE, IdPrefix.RUN, IdPrefix.OUTCOME, IdPrefix.ATTRIBUTION):
        assert record not in GRAPH_NODE_PREFIXES


def test_canonical_json_is_order_independent():
    assert canonical_json({"b": 1, "a": [1, "é"]}) == '{"a":[1,"é"],"b":1}'
    assert canonical_json({"a": 1, "b": 2}) == canonical_json({"b": 2, "a": 1})


def test_content_hash_format():
    h = content_hash("hello")
    assert h == "sha256:2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
