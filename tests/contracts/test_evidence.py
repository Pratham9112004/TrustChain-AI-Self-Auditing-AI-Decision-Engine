"""Source -> Evidence -> Claim provenance chain."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.contracts import Claim, Evidence, IdPrefix, Source, content_hash
from core.contracts.evidence import derivation_cycles
from tests.contracts.builders import T0, evidence


def test_evidence_hash_must_match_content():
    Evidence.model_validate(evidence("ev_1", "amount: 10"))
    bad = evidence("ev_1", "amount: 10")
    bad["content"] = "amount: 99"  # altered after hashing
    with pytest.raises(ValidationError, match="content_hash does not match"):
        Evidence.model_validate(bad)


def test_evidence_needs_timezone_aware_provenance_time():
    bad = evidence("ev_1", "x")
    bad["provenance"]["extracted_at"] = "2026-11-03T10:00:00"
    with pytest.raises(ValidationError):
        Evidence.model_validate(bad)


def test_source_case_id_is_explicit():
    base = {"id": "src_1", "source_type": "paystub", "received_at": T0}
    base["content_hash"] = content_hash("raw")
    with pytest.raises(ValidationError, match="case_id"):
        Source.model_validate(base)  # must say None explicitly for shared data
    Source.model_validate({**base, "case_id": None})


def test_unknown_fields_are_rejected():
    with pytest.raises(ValidationError, match="Extra inputs"):
        Claim.model_validate({"id": "clm_x", "field": "a", "value": 1, "valu": 2})


def test_agent_claim_may_be_ungrounded_but_observation_may_not():
    c = Claim(id="clm_x", field="a.b", value=1)
    assert c.author is IdPrefix.AGENT_CLAIM and not c.is_derived
    with pytest.raises(ValidationError, match="must cite evidence_ids or derived_from"):
        Claim(id="obs_x", field="a.b", value=1)


def test_claim_is_observed_or_derived_not_both():
    with pytest.raises(ValidationError, match="not both"):
        Claim(
            id="obs_x",
            field="a",
            value=1,
            evidence_ids=("ev_1",),
            derived_from=("obs_y",),
            derivation="f",
        )


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"derived_from": ("obs_y",)}, "must name their derivation"),
        ({"evidence_ids": ("ev_1",), "derivation": "f"}, "derived_from is empty"),
        ({"derived_from": ("obs_x",), "derivation": "f"}, "derived from itself"),
        ({"derived_from": ("clm_y",), "derivation": "f"}, "another author's claims"),
    ],
)
def test_derivation_rules(kwargs, match):
    with pytest.raises(ValidationError, match=match):
        Claim(id="obs_x", field="a", value=1, **kwargs)


def test_agent_cannot_derive_from_observations():
    with pytest.raises(ValidationError, match="another author's claims"):
        Claim(id="clm_x", field="a", value=1, derived_from=("obs_y",), derivation="f")


def test_claim_confidence_is_a_probability():
    with pytest.raises(ValidationError):
        Claim(id="clm_x", field="a", value=1, confidence=1.5)


def test_derivation_cycles_finds_only_cycle_members():
    def d(cid, *deps):
        return Claim(id=cid, field="a", value=1, derived_from=deps, derivation="f")

    claims = [
        d("obs_a", "obs_b"),
        d("obs_b", "obs_c"),
        d("obs_c", "obs_a"),  # a -> b -> c -> a
        d("obs_d", "obs_a"),  # feeds into the cycle but is not on it
        d("obs_e", "obs_outside"),  # reference outside the set is ignored
    ]
    assert derivation_cycles(claims) == ["obs_a", "obs_b", "obs_c"]
    assert derivation_cycles(claims[3:]) == []
