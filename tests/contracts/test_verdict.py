"""The verdict rule and the Verdict contract (ADR-032), independent of any trace."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from core.contracts import (
    BLOCKER_LEVEL,
    Blocker,
    BlockerCode,
    BlockerLevel,
    Decision,
    PolicyResult,
    Verdict,
    VerdictCode,
    VerdictWarning,
    WarningCode,
    compute_blockers,
    compute_warnings,
    decide_verdict,
)
from core.contracts.verdict import violates_deny


def verdict(**patch: Any) -> dict[str, Any]:
    base = {
        "id": "vd_1",
        "proposal_id": "prop_1",
        "proposed_decision": "approve",
        "code": "allow",
        "blockers": [],
        "warnings": [],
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


B = {
    code: Blocker(code=code, subject=None if code is BlockerCode.LOW_CONFIDENCE else "pr_1")
    for code in BlockerCode
}
W = VerdictWarning(code=WarningCode.CLAIM_UNSUPPORTED, subject="cv_1")


# ---------------------------------------------------------------------- the rule


def test_only_a_violated_hard_constraint_blocks():
    assert {c for c, lvl in BLOCKER_LEVEL.items() if lvl is BlockerLevel.BLOCK} == {
        BlockerCode.POLICY_DENY
    }
    assert set(BLOCKER_LEVEL) == set(BlockerCode)


@pytest.mark.parametrize(
    ("blockers", "warnings", "expected"),
    [
        ((), (), VerdictCode.ALLOW),
        ((), (W,), VerdictCode.ALLOW_WITH_WARNINGS),
        ((B[BlockerCode.LOW_CONFIDENCE],), (), VerdictCode.ESCALATE_TO_HUMAN),
        ((B[BlockerCode.UNRESOLVED_CONFLICT],), (W,), VerdictCode.ESCALATE_TO_HUMAN),
        ((B[BlockerCode.POLICY_DENY],), (), VerdictCode.BLOCK),
        # BLOCK wins over any escalation and any warning
        ((B[BlockerCode.LOW_CONFIDENCE], B[BlockerCode.POLICY_DENY]), (W,), VerdictCode.BLOCK),
    ],
)
def test_decision_table(blockers, warnings, expected):
    assert decide_verdict(blockers, warnings) is expected
    assert decide_verdict(iter(blockers), iter(warnings)) is expected  # any iterable


@pytest.mark.parametrize("code", [c for c in BlockerCode if c is not BlockerCode.POLICY_DENY])
def test_every_other_blocker_escalates(code):
    assert decide_verdict((B[code],), ()) is VerdictCode.ESCALATE_TO_HUMAN


def _pr(status: str, effect: str | None, subjects: tuple[str, ...] = ()) -> PolicyResult:
    return PolicyResult(
        id="pr_1",
        rule_id="rule_r",
        rule_version="1",
        status=status,
        effect=effect,
        subject_ids=subjects,
    )


@pytest.mark.parametrize(
    ("proposed", "forbidden", "violated"),
    [
        (Decision.APPROVE, False, True),
        (Decision.DENY, False, False),
        (Decision.ESCALATE_TO_HUMAN, False, False),
        (Decision.APPROVE, True, True),
        (Decision.DENY, True, True),  # a forbidden tool/source/decision breaks the process
        (Decision.ESCALATE_TO_HUMAN, True, True),
    ],
)
def test_which_proposals_violate_a_deny(proposed, forbidden, violated):
    pr = _pr("fail", "deny", ("prop_1",) if forbidden else ())
    assert violates_deny(pr, proposed) is violated
    found = dict(
        proposed_decision=proposed,
        policy_results=(pr,),
        conflicts=(),
        missing_info=(),
        verifications=(),
    )
    blockers = {b.key for b in _finding(found)}
    warnings = {w.key for w in compute_warnings(**found)}
    if violated:
        assert blockers == {("policy_deny", "pr_1")} and warnings == set()
    else:
        assert blockers == set() and warnings == {("policy_deny_agreed", "pr_1")}


def _finding(found: dict[str, Any]) -> tuple[Blocker, ...]:
    from core.contracts import ConfidenceBreakdown

    conf = ConfidenceBreakdown.model_validate(verdict()["confidence"])
    return compute_blockers(**found, omissions=(), unresolved_refs=(), confidence=conf)


@pytest.mark.parametrize(
    ("status", "effect", "blocker", "warning"),
    [
        ("pass", None, None, None),
        ("fail", "escalate", "policy_escalate", None),
        ("fail", "flag", None, "policy_flag"),
        ("not_evaluable", "deny", "policy_not_evaluable", None),
        ("not_evaluable", "escalate", "policy_not_evaluable", None),
        ("not_evaluable", "flag", None, "policy_flag"),
    ],
)
def test_policy_result_effects(status, effect, blocker, warning):
    found = dict(
        proposed_decision=Decision.APPROVE,
        policy_results=(_pr(status, effect),),
        conflicts=(),
        missing_info=(),
        verifications=(),
    )
    assert [b.code.value for b in _finding(found)] == ([blocker] if blocker else [])
    assert [w.code.value for w in compute_warnings(**found)] == ([warning] if warning else [])


# ---------------------------------------------------------------------- the contract


def test_clean_allow():
    v = Verdict.model_validate(verdict())
    assert v.code is VerdictCode.ALLOW and v.may_execute and not v.requires_human


@pytest.mark.parametrize("proposed", ["approve", "deny", "escalate_to_human"])
def test_any_proposed_action_can_be_allowed(proposed):
    v = Verdict.model_validate(verdict(proposed_decision=proposed))
    assert v.may_execute


def test_code_must_follow_from_blockers_and_warnings():
    conflict = [{"code": "unresolved_conflict", "subject": "cf_1"}]
    _invalid("contradicts its own blockers", blockers=conflict)
    _invalid("contradicts its own blockers", code="block", blockers=conflict)
    v = Verdict.model_validate(verdict(code="escalate_to_human", blockers=conflict))
    assert v.requires_human and not v.may_execute
    warn = [{"code": "claim_unsupported", "subject": "cv_1"}]
    _invalid("contradicts its own blockers", warnings=warn)
    assert Verdict.model_validate(verdict(code="allow_with_warnings", warnings=warn)).may_execute
    deny = [{"code": "policy_deny", "subject": "pr_1"}]
    _invalid("contradicts its own blockers", code="escalate_to_human", blockers=deny)
    blocked = Verdict.model_validate(verdict(code="block", blockers=deny))
    assert not blocked.may_execute and not blocked.requires_human


def test_low_confidence_blocker_tracks_threshold():
    low = verdict()["confidence"] | {"overall": 0.5}
    _invalid("LOW_CONFIDENCE blocker must be present", code="escalate_to_human", confidence=low)
    Verdict.model_validate(
        verdict(
            code="escalate_to_human",
            confidence=low,
            blockers=[{"code": "low_confidence", "subject": None}],
        )
    )
    _invalid(
        "LOW_CONFIDENCE blocker must be present",
        code="escalate_to_human",
        blockers=[{"code": "low_confidence", "subject": None}],
    )


def test_blockers_and_warnings_are_unique():
    b = {"code": "unresolved_conflict", "subject": "cf_1"}
    _invalid("lists a blocker twice", code="escalate_to_human", blockers=[b, b])
    w = {"code": "claim_unsupported", "subject": "cv_1"}
    _invalid("lists a warning twice", code="allow_with_warnings", warnings=[w, w])


def test_verdict_rationale_must_name_generator():
    _invalid("must name its generator", rationale={"text": "ok"})


def test_a_warning_always_names_its_subject():
    with pytest.raises(ValidationError):
        VerdictWarning.model_validate({"code": "claim_unsupported", "subject": None})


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
        b = Blocker.model_validate(data)
        assert b.key == (code, subject) and b.level is BlockerLevel.ESCALATE
    else:
        with pytest.raises(ValidationError):
            Blocker.model_validate(data)
