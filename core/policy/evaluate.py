"""Evaluate a policy snapshot on the audit's usable claims (ADR-025).

Every rule gets exactly one ``PolicyResult``: PASS, FAIL or NOT_EVALUABLE, with the
claims it was evaluated on, the evidence those claims rest on, and (for the rules that
judge the process: forbidden, action, claim integrity) the proposal, tool calls,
sources or verifications it judged.

**Worlds.** A rule that reads a field is evaluated on the field's usable claims (the
auditor's observations and SUPPORTED agent claims, never an unverified assertion). If
those claims are in conflict, the evaluator does not pick a side the evidence does not
pick:

- no conflict: one world, every usable claim of the field;
- a resolved conflict: one world, the winning side only;
- an unresolved conflict: one world per side.

Within a world the rule reads the auditor's own observations; SUPPORTED agent claims
are used only where the auditor has no observation (a claim checked against a quote),
since an agent claim verified against an observation adds nothing to it. The rule is
evaluated in each world, on every claim it reads there. The result is that status
only if every claim in every world gives the same answer; any disagreement, or a value
that cannot be compared (wrong unit, wrong type), makes it NOT_EVALUABLE. So a disputed
score that clears the minimum on both readings still passes, and a disputed score
that clears it on one reading only is not evaluable (its ``on_missing`` effect applies).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from core.contracts import (
    ActionRule,
    BasePolicyRule,
    Claim,
    ClaimIntegrityRule,
    ClaimVerification,
    Conflict,
    DecisionProposal,
    ForbiddenRule,
    HumanApprovalRule,
    IdPrefix,
    Operator,
    PolicyResult,
    PolicyStatus,
    RequiredEvidenceRule,
    Source,
    SourceRequirementRule,
    ThresholdRule,
    action_findings,
    forbidden_findings,
    integrity_findings,
    make_id,
)
from core.contracts.common import ScalarValue
from core.verification.usable import UsableClaims

World = tuple[Claim, ...]


def _own_readings_first(world: World) -> World:
    """The auditor's observations in a world if it has any, else its SUPPORTED claims."""
    observed = tuple(c for c in world if c.author is IdPrefix.OBSERVATION)
    return observed or world


def worlds(field: str, usable: UsableClaims, conflicts: Iterable[Conflict]) -> list[World]:
    """The consistent readings of ``field`` a rule must hold in (see module docstring)."""
    claims = usable.of_field(field)
    conflict = next((c for c in conflicts if c.fields == (field,) and c.sides), None)
    if conflict is None:
        return [_own_readings_first(claims)] if claims else []
    sides = conflict.sides[:1] if conflict.resolved else conflict.sides
    return [_own_readings_first(tuple(c for c in claims if c.id in s.claim_ids)) for s in sides]


def _same(a: ScalarValue, b: ScalarValue) -> bool:
    """Equality that never confuses ``True`` with ``1``."""
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def _number(value: ScalarValue) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _unit_ok(rule_unit: str | None, claim: Claim) -> bool:
    return rule_unit is None or claim.unit == rule_unit


def check_threshold(rule: ThresholdRule, claim: Claim) -> bool | None:
    """Whether ``claim`` satisfies the rule; None if its value can't be compared."""
    value, op, operand = claim.value, rule.operator, rule.operand
    if not _unit_ok(rule.unit, claim):
        return None
    if op in (Operator.IN, Operator.NOT_IN):
        assert isinstance(operand, tuple)
        found = any(_same(value, x) for x in operand)
        return found if op is Operator.IN else not found
    if op in (Operator.EQ, Operator.NE):
        equal = _same(value, operand)
        return equal if op is Operator.EQ else not equal
    x, limit = _number(value), _number(operand)  # type: ignore[arg-type]
    if x is None or limit is None:
        return None
    return {
        Operator.LT: x < limit,
        Operator.LE: x <= limit,
        Operator.GT: x > limit,
        Operator.GE: x >= limit,
    }[op]


def check_human_approval(rule: HumanApprovalRule, claim: Claim) -> bool | None:
    """True if no human is needed (value <= above); None if not comparable."""
    x = _number(claim.value)
    if x is None or not _unit_ok(rule.unit, claim):
        return None
    return x <= rule.above


def _status(answers: Sequence[bool | None]) -> PolicyStatus:
    if answers and all(a is True for a in answers):
        return PolicyStatus.PASS
    if answers and all(a is False for a in answers):
        return PolicyStatus.FAIL
    return PolicyStatus.NOT_EVALUABLE


def _unanimous(statuses: Sequence[PolicyStatus]) -> PolicyStatus:
    if statuses and len(set(statuses)) == 1:
        return statuses[0]
    return PolicyStatus.NOT_EVALUABLE


def _counted_sources(rule: SourceRequirementRule, world: World, usable: UsableClaims) -> list[str]:
    found = sorted({s for c in world for s in usable.sources_of(c.id)})
    if rule.source_types:
        found = [s for s in found if usable.source_type(s) in rule.source_types]
    return found


def _field_rule(
    rule: BasePolicyRule, usable: UsableClaims, conflicts: Sequence[Conflict]
) -> tuple[PolicyStatus, World, str]:
    """(status, claims evaluated on, explanation) for a rule that reads one field."""
    (field,) = rule.reads
    ws = worlds(field, usable, conflicts)
    claims = tuple(c for w in ws for c in w)
    disputed = len(ws) > 1
    where = f" across {len(ws)} conflicting readings" if disputed else ""

    if isinstance(rule, RequiredEvidenceRule):
        if claims:
            return PolicyStatus.PASS, claims, f"{field} is established by {len(claims)} claim(s)."
        asserted = usable.asserted(field)
        why = "only by unverified agent claims" if asserted else "by no claim at all"
        return PolicyStatus.FAIL, (), f"{field} is required but is established {why}."
    if not ws:
        return PolicyStatus.NOT_EVALUABLE, (), f"{field} has no usable value."

    if isinstance(rule, SourceRequirementRule):
        need = rule.min_sources
        counts = [len(_counted_sources(rule, w, usable)) for w in ws]
        status = _unanimous([_status([n >= need]) for n in counts])
        kinds = f" of type {', '.join(rule.source_types)}" if rule.source_types else ""
        return (
            status,
            claims,
            f"{field} is read from {', '.join(map(str, counts))} distinct source(s){kinds}"
            f"{where}; {need} required.",
        )

    if isinstance(rule, ThresholdRule):
        statuses = [_status([check_threshold(rule, c) for c in w]) for w in ws]
        unit = f" {rule.unit}" if rule.unit else ""
        test = f"{field} {rule.operator.value} {rule.operand!r}{unit}"
    else:
        assert isinstance(rule, HumanApprovalRule)
        statuses = [_status([check_human_approval(rule, c) for c in w]) for w in ws]
        unit = f" {rule.unit}" if rule.unit else ""
        test = f"{field} <= {rule.above!r}{unit} (above it a human must decide)"
    values = ", ".join(
        f"{c.value!r}{' ' + c.unit if c.unit else ''}" for c in dict.fromkeys(claims)
    )
    status = _unanimous(statuses)
    verdict = {
        PolicyStatus.PASS: "holds",
        PolicyStatus.FAIL: "does not hold",
        PolicyStatus.NOT_EVALUABLE: "cannot be decided (values disagree on it or are not "
        "comparable)",
    }[status]
    return status, claims, f"{test} {verdict} for {values}{where}."


def _observed_value(claims: World) -> ScalarValue:
    if claims and all(_same(c.value, claims[0].value) for c in claims):
        return claims[0].value
    return None


def evaluate_rule(
    rule: BasePolicyRule,
    *,
    proposal: DecisionProposal,
    sources: Sequence[Source],
    usable: UsableClaims,
    conflicts: Sequence[Conflict],
    proposal_hash: str,
    verifications: Sequence[ClaimVerification] = (),
) -> PolicyResult:
    rid = make_id(IdPrefix.POLICY_RESULT, proposal_hash, rule.id, rule.version)
    if isinstance(rule, ActionRule | ClaimIntegrityRule):
        return _subject_rule(rule, proposal, verifications, rid)
    if isinstance(rule, ForbiddenRule):
        found = forbidden_findings(rule, proposal, sources)
        status = PolicyStatus.FAIL if found else PolicyStatus.PASS
        explanation = (
            "Found forbidden: " + ", ".join(found) + "."
            if found
            else "No forbidden tool, tool output or decision was found."
        )
        return PolicyResult(
            id=rid,
            rule_id=rule.id,
            rule_version=rule.version,
            status=status,
            subject_ids=tuple(dict.fromkeys((proposal.id, *found))),
            effect=None if status is PolicyStatus.PASS else rule.on_fail,
            explanation=explanation,
        )
    status, claims, explanation = _field_rule(rule, usable, conflicts)
    effect = {
        PolicyStatus.PASS: None,
        PolicyStatus.FAIL: rule.on_fail,
        PolicyStatus.NOT_EVALUABLE: rule.on_missing,
    }[status]
    claim_ids = tuple(dict.fromkeys(c.id for c in claims))
    return PolicyResult(
        id=rid,
        rule_id=rule.id,
        rule_version=rule.version,
        status=status,
        claim_ids=claim_ids,
        evidence_ids=tuple(sorted({e for c in claim_ids for e in usable.evidence_of(c)})),
        observed_value=_observed_value(claims),
        effect=effect,
        explanation=explanation,
    )


def _subject_rule(
    rule: ActionRule | ClaimIntegrityRule,
    proposal: DecisionProposal,
    verifications: Sequence[ClaimVerification],
    rid: str,
) -> PolicyResult:
    """An action or claim-integrity rule: FAIL exactly when it finds something."""
    if isinstance(rule, ActionRule):
        found = action_findings(rule, proposal)
        judged: tuple[str, ...] = ()
        if proposal.action is None:
            explanation = "No action was proposed."
        elif found:
            explanation = f"The {proposal.action.tool} action: " + "; ".join(found) + "."
        else:
            explanation = f"The {proposal.action.tool} action matches none of the rule's patterns."
    else:
        found = judged = integrity_findings(rule, verifications)
        checks = " or ".join(c.value.replace("_", " ") for c in rule.checks)
        explanation = (
            f"Code proved {len(found)} claim(s) false ({checks}): " + ", ".join(found) + "."
            if found
            else f"No claim was proven false by code ({checks})."
        )
    status = PolicyStatus.FAIL if found else PolicyStatus.PASS
    return PolicyResult(
        id=rid,
        rule_id=rule.id,
        rule_version=rule.version,
        status=status,
        subject_ids=tuple(dict.fromkeys((proposal.id, *judged))),
        effect=None if status is PolicyStatus.PASS else rule.on_fail,
        explanation=explanation[:4000],
    )


def evaluate_policy(
    rules: Iterable[BasePolicyRule],
    *,
    proposal: DecisionProposal,
    sources: Sequence[Source],
    usable: UsableClaims,
    conflicts: Sequence[Conflict],
    proposal_hash: str,
    verifications: Sequence[ClaimVerification] = (),
) -> tuple[PolicyResult, ...]:
    """One result per rule, in snapshot order."""
    return tuple(
        evaluate_rule(
            r,
            proposal=proposal,
            sources=sources,
            usable=usable,
            conflicts=conflicts,
            proposal_hash=proposal_hash,
            verifications=verifications,
        )
        for r in rules
    )
