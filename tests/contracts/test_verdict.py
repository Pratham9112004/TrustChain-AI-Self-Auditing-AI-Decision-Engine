"""Verdict safety rules (ADR-007), independent of any trace."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from core.contracts import Blocker, Verdict


def verdict(**patch: Any) -> dict[str, Any]:
    base = {
        "id": "vd_1",
        "proposal_id": "prop_1",
        "proposed_decision": "approve",
        "decision": "approve",
        "blockers": [],
        "confidence": {
            "overall": 0.9,
            "method": "m",
            "components": [{"name": "a", "value": 0.9, "weight": 1, "explanation": "e"}],
            "escalation_threshold": 0.7,
        },
        "rationale": {"text": "ok", "generator": "template", "generator_version": "1"},
    }
    base.update(patch)
    return base


def _invalid(match: str, **patch: Any) -> None:
    with pytest.raises(ValidationError, match=match):
        Verdict.model_validate(verdict(**patch))


def test_clean_approval():
    v = Verdict.model_validate(verdict())
    assert v.agrees_with_proposal


def test_cannot_approve_what_was_not_proposed():
    _invalid("cannot APPROVE what the agent did not propose", proposed_decision="deny")
    _invalid("cannot APPROVE what the agent did not propose", proposed_decision="escalate_to_human")


def test_cannot_approve_with_blockers():
    _invalid(
        r"APPROVE is not allowed with blockers: unresolved_conflict\(cf_1\)",
        blockers=[{"code": "unresolved_conflict", "subject": "cf_1"}],
    )


def test_escalation_is_always_allowed():
    for proposed in ("approve", "deny", "escalate_to_human"):
        v = Verdict.model_validate(
            verdict(proposed_decision=proposed, decision="escalate_to_human")
        )
        assert v.agrees_with_proposal is (proposed == "escalate_to_human")


def test_deny_override_needs_a_policy_deny():
    _invalid(
        "only turn a proposal into DENY via a policy DENY",
        decision="deny",
        blockers=[{"code": "policy_escalate", "subject": "pr_1"}],
    )
    Verdict.model_validate(
        verdict(decision="deny", blockers=[{"code": "policy_deny", "subject": "pr_1"}])
    )


def test_endorsing_a_proposed_deny_needs_no_policy():
    Verdict.model_validate(verdict(proposed_decision="deny", decision="deny"))


def test_low_confidence_blocker_tracks_threshold():
    low = verdict()["confidence"] | {"overall": 0.5}
    _invalid("LOW_CONFIDENCE blocker must be present", decision="escalate_to_human", confidence=low)
    Verdict.model_validate(
        verdict(
            decision="escalate_to_human",
            confidence=low,
            blockers=[{"code": "low_confidence", "subject": None}],
        )
    )
    _invalid(
        "LOW_CONFIDENCE blocker must be present",
        decision="escalate_to_human",
        blockers=[{"code": "low_confidence", "subject": None}],
    )


def test_blockers_are_unique():
    b = {"code": "unresolved_conflict", "subject": "cf_1"}
    _invalid("lists a blocker twice", decision="escalate_to_human", blockers=[b, b])


def test_verdict_rationale_must_name_generator():
    _invalid("must name its generator", rationale={"text": "ok"})


@pytest.mark.parametrize(
    ("code", "subject", "ok"),
    [
        ("low_confidence", None, True),
        ("low_confidence", "cf_1", False),
        ("unresolved_conflict", None, False),
        ("unresolved_reference", "ev_ghost", True),
        ("unresolved_reference", "trc_1", False),  # not a graph-node id
    ],
)
def test_blocker_subjects(code, subject, ok):
    data = {"code": code, "subject": subject}
    if ok:
        assert Blocker.model_validate(data).key == (code, subject)
    else:
        with pytest.raises(ValidationError):
            Blocker.model_validate(data)
