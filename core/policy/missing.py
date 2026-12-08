"""Missing information: what the decision needs, and which single item matters most.

**What is missing** comes from the policy pack's requirements (ADR-027). A rule needs
its field when:

- a ``required_evidence`` rule FAILS (the field was not established);
- a ``source_requirement`` rule FAILS (read, but not from the sources it requires);
- any field-reading rule is NOT_EVALUABLE.

The missing item is then traced to its root. A field with usable claims is missing
only if those claims are in an unresolved conflict (``disputed``); a rule that is not
evaluable for another reason (a unit it can't compare) is not a missing-information
problem, and its result says why. A field with no usable claim that the domain derives
(e.g. a ratio) is expanded to the inputs that are missing, so the item asked for is
something a document can supply (the monthly budget, not the cost share derived from it).
Otherwise the field is ``unverified`` (only agent claims that failed verification) or
``absent`` (no claim at all). One item per field; if rules disagree on the reason, the
first of absent, unverified, disputed, uncorroborated wins.

**Ranking: "what single item would most change the verdict".** For each item ``i``:

- ``clearable(i)`` = the results of the rules that need ``i``, the unresolved conflicts
  about its field, and ``i`` itself (``core.contracts.clearable_by``);
- ``B`` = the blockers the findings raise now, apart from LOW_CONFIDENCE, which is
  scored after this stage (``core.contracts.finding_blockers``);
- ``would_clear(i) = B ∩ clearable(i)``: optimistically, supplying ``i`` with a value
  every rule accepts removes exactly these blockers;
- ``unblocks(i)`` = ``B`` is not empty and ``B ⊆ would_clear(i)``: this one item would
  leave the verdict with no finding blocker, so it could turn an escalation into the
  agent's proposed decision.

Items are ordered by ``core.contracts.missing_info_order_key``: unblocking items
first, then by the number of blockers cleared, then by the strongest effect of the rules
that need the item (the downside if it turns out unfavourable), then by field. The
trace recomputes ``would_clear``, ``unblocks`` and the order, so the ranking is a
byproduct of the findings, not a story about them.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from core.contracts import (
    BLOCKING_EFFECTS,
    BasePolicyRule,
    ClaimVerification,
    Conflict,
    Decision,
    IdPrefix,
    MissingImpact,
    MissingInfo,
    MissingReason,
    Omission,
    PolicyResult,
    PolicyStatus,
    RequiredEvidenceRule,
    RuleKind,
    SourceRequirementRule,
    clearable_by,
    finding_blockers,
    make_id,
    missing_info_order_key,
)
from core.contracts.policy import FIELD_RULE_KINDS
from core.verification.pack import VerificationPack
from core.verification.usable import UsableClaims

#: When rules disagree on why a field is missing, the first of these wins.
REASON_PRIORITY = (
    MissingReason.ABSENT,
    MissingReason.UNVERIFIED,
    MissingReason.DISPUTED,
    MissingReason.UNCORROBORATED,
)


def _derivation_inputs(pack: VerificationPack | None, field: str) -> tuple[str, ...] | None:
    if pack is None:
        return None
    for d in pack.derivations.values():
        if d.output == field:
            return d.inputs
    return None


def missing_roots(
    field: str,
    usable: UsableClaims,
    conflicts: Sequence[Conflict],
    pack: VerificationPack | None,
    _seen: frozenset[str] = frozenset(),
) -> dict[str, MissingReason]:
    """The fields that must be supplied for ``field`` to be usable, with the reason."""
    if usable.of_field(field):
        disputed = any(not c.resolved and field in c.fields for c in conflicts)
        return {field: MissingReason.DISPUTED} if disputed else {}
    inputs = _derivation_inputs(pack, field)
    if inputs is not None and field not in _seen:
        out: dict[str, MissingReason] = {}
        for f in inputs:
            for k, v in missing_roots(f, usable, conflicts, pack, _seen | {field}).items():
                out.setdefault(k, v)
        if out:
            return out
        return {field: MissingReason.ABSENT}
    if usable.asserted(field):
        return {field: MissingReason.UNVERIFIED}
    return {field: MissingReason.ABSENT}


def _needs(
    rule: BasePolicyRule,
    result: PolicyResult,
    usable: UsableClaims,
    conflicts: Sequence[Conflict],
    pack: VerificationPack | None,
) -> dict[str, MissingReason]:
    if RuleKind(rule.kind) not in FIELD_RULE_KINDS:
        return {}
    (field,) = rule.reads
    if isinstance(rule, SourceRequirementRule) and result.status is PolicyStatus.FAIL:
        return {field: MissingReason.UNCORROBORATED}
    if result.status is PolicyStatus.NOT_EVALUABLE or (
        isinstance(rule, RequiredEvidenceRule) and result.status is PolicyStatus.FAIL
    ):
        return missing_roots(field, usable, conflicts, pack)
    return {}


_REASON_TEXT = {
    MissingReason.ABSENT: "no source in the case file states it and no claim establishes it",
    MissingReason.UNVERIFIED: "only the agent asserts it, and verification did not support it",
    MissingReason.DISPUTED: "the sources disagree and the reliability vote is not clear",
    MissingReason.UNCORROBORATED: "it is read, but not from the sources a rule requires",
}


def missing_information(
    rules: Sequence[BasePolicyRule],
    results: Sequence[PolicyResult],
    *,
    usable: UsableClaims,
    conflicts: Sequence[Conflict],
    verifications: Iterable[ClaimVerification],
    omissions: Iterable[Omission],
    unresolved_refs: Iterable[str],
    pack: VerificationPack | None,
    proposal_hash: str,
    proposed_decision: Decision,
) -> tuple[MissingInfo, ...]:
    """The ranked missing items (rank 1 = the item that would change the verdict most)."""
    by_rule = {r.rule_id: r for r in results}
    reasons: dict[str, MissingReason] = {}
    needed_by: dict[str, list[str]] = {}
    for rule in rules:
        result = by_rule[rule.id]
        for field, reason in _needs(rule, result, usable, conflicts, pack).items():
            known = reasons.get(field)
            if known is None or REASON_PRIORITY.index(reason) < REASON_PRIORITY.index(known):
                reasons[field] = reason
            needed_by.setdefault(field, []).append(rule.id)  # each rule is seen once

    draft: list[MissingInfo] = []
    for field in sorted(reasons):
        required_by = tuple(sorted(needed_by[field]))
        blocking = any(by_rule[r].effect in BLOCKING_EFFECTS for r in required_by)
        sources = pack.source_types_for(field) if pack else ()
        where = f" It could come from: {', '.join(sources)}." if sources else ""
        draft.append(
            MissingInfo(
                id=make_id(IdPrefix.MISSING_INFO, proposal_hash, field),
                field=field,
                reason=reasons[field],
                required_by=required_by,
                impact=MissingImpact.BLOCKING if blocking else MissingImpact.DEGRADING,
                description=(
                    f"{field} is {reasons[field].value}: {_REASON_TEXT[reasons[field]]}. "
                    f"Needed by {', '.join(required_by)}.{where}"
                ),
                suggested_sources=sources,
            )
        )

    blockers = finding_blockers(
        proposed_decision=proposed_decision,
        policy_results=results,
        conflicts=conflicts,
        missing_info=draft,
        verifications=verifications,
        omissions=omissions,
        unresolved_refs=unresolved_refs,
    )
    blocking_subjects = {b.subject for b in blockers if b.subject is not None}
    scored = []
    for m in draft:
        clear = tuple(sorted(blocking_subjects & clearable_by(m, results, conflicts)))
        unblocks = bool(blocking_subjects) and blocking_subjects <= set(clear)
        scored.append(m.model_copy(update={"would_clear": clear, "unblocks": unblocks}))
    rule_map = {r.id: r for r in rules}
    scored.sort(key=lambda m: missing_info_order_key(m, rule_map))
    return tuple(
        MissingInfo.model_validate({**m.model_dump(), "rank": i})
        for i, m in enumerate(scored, start=1)
    )
