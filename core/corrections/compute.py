"""Corrections computed from a finished trace (ADR-056).

One correction per blocker and per warning of the verdict, in the verdict's order, with
two exceptions that keep the list short and non-repetitive:

- a claim proven false by a claim-integrity rule is explained once, by that rule's
  correction; its own UNSUPPORTED/CONTRADICTED finding adds no second correction;
- informational warnings that ask nothing of the agent (a conflict the auditor settled,
  a hard rule the proposal already agrees with) get none.

The instructions are templates filled from the trace. ``describe`` lets an integration
name things the core can't (for example, the file path behind an evidence ID the agent
cited); it is optional and only adds words.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from core.contracts import (
    ActionRule,
    AuditTrace,
    BlockerCode,
    BlockerLevel,
    ClaimIntegrityRule,
    ClaimVerification,
    IdPrefix,
    PolicyResult,
    UnsupportedReason,
    WarningCode,
    make_id,
)
from core.contracts.corrections import Correction, CorrectionSeverity

Describe = Callable[[str], str | None]

#: Warnings that ask nothing of the agent.
_INFORMATIONAL = frozenset({WarningCode.CONFLICT_RESOLVED, WarningCode.POLICY_DENY_AGREED})

_REASON_ADVICE: dict[UnsupportedReason, str] = {
    UnsupportedReason.NO_RESOLVABLE_CITATION: (
        "It cites nothing the auditor could find. Cite a file in the project (with an exact "
        "quote), or drop the claim."
    ),
    UnsupportedReason.CITATION_SILENT: (
        "The cited evidence does not say this. Cite the passage that does, quoting it exactly."
    ),
    UnsupportedReason.CITATION_OTHER_FIELD: (
        "The cited evidence is about something else. Cite the passage about this claim."
    ),
    UnsupportedReason.AMBIGUOUS_EXCERPT: (
        "The cited passage holds several candidate values. Quote the exact one."
    ),
    UnsupportedReason.UNPARSEABLE: "The claimed value can't be read; state it plainly.",
    UnsupportedReason.LLM_ABSTAINED: (
        "Only a reading of meaning could check this, and none confirmed it. Quote the source "
        "verbatim instead, so code can check it."
    ),
    UnsupportedReason.LLM_CITATION_INVALID: (
        "The meaning check could not ground it. Quote the source verbatim instead."
    ),
    UnsupportedReason.LLM_MALFORMED_RESPONSE: (
        "The meaning check failed. Quote the source verbatim instead, so code can check it."
    ),
    UnsupportedReason.SELF_REPORTED_ONLY: (
        "Only text you supplied backs it (a pasted page, command output or a statement), "
        "which the auditor can't re-read. Cite a project file that says it, or leave it to "
        "the person reviewing."
    ),
    UnsupportedReason.QUOTE_NOT_FOUND: (
        "The quoted text is not in the cited source. Copy the quote exactly from the file, "
        "or drop the claim."
    ),
}


def _cid(trace: AuditTrace, code: str, subject: str | None) -> str:
    return make_id(IdPrefix.CORRECTION, trace.trace_id, code, subject)


def _clip(text: str, limit: int = 3800) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


class _Builder:
    def __init__(self, trace: AuditTrace, describe: Describe | None) -> None:
        self.t = trace
        self.describe = describe or (lambda _id: None)
        self.nodes = trace.nodes()
        self.rules = {r.id: r for r in trace.policy_rules}
        self.claims = {c.id: c for c in trace.proposal.claims}
        self.verifications = {v.id: v for v in trace.verifications}

    def name(self, node_id: str) -> str:
        label = self.describe(node_id)
        return f"{node_id} ({label})" if label else node_id

    def claim_text(self, v: ClaimVerification) -> str:
        c = self.claims.get(v.claim_id)
        if c is None:
            return v.claim_id
        value = str(c.value)
        value = value if len(value) <= 200 else value[:197] + "..."
        cites = ", ".join(self.name(e) for e in c.evidence_ids) or "nothing"
        return f"claim {c.id} ({c.field} = {value!r}, citing {cites})"

    def falsified(self, pr: PolicyResult) -> list[str]:
        out = []
        for s in pr.subject_ids:
            v = self.verifications.get(s)
            if v is None:
                continue
            if v.reason is UnsupportedReason.QUOTE_NOT_FOUND:
                out.append(f"{self.claim_text(v)} quotes text the source does not contain")
            else:
                out.append(f"{self.claim_text(v)} is contradicted: {v.explanation}")
        return out

    # ------------------------------------------------------------------ per finding

    def policy(self, code: BlockerCode | WarningCode, pr: PolicyResult) -> tuple[str, str]:
        rule = self.rules.get(pr.rule_id)
        desc = rule.description if rule else pr.rule_id
        why = pr.explanation or ""
        if isinstance(rule, ClaimIntegrityRule):
            claims = self.falsified(pr)
            return (
                "Fix or drop the claims code proved false, then resubmit: "
                + "; ".join(claims)
                + ".",
                f"{rule.id}: {desc}",
            )
        if isinstance(rule, ActionRule):
            if code is BlockerCode.POLICY_DENY:
                return (
                    f"Do not run this action. {desc} Find a safer way to reach the goal, or ask "
                    "the user; only editing the project's policy file changes this rule.",
                    why,
                )
            return (f"A person must approve this action first: {desc}", why)
        if code is BlockerCode.POLICY_DENY:
            return (f"The decision violates a hard rule: {desc} Change the decision.", why)
        if code is BlockerCode.POLICY_NOT_EVALUABLE:
            return (
                f"The rule '{desc}' could not be checked. Supply what it needs (see the "
                "missing information), citing a project file.",
                why,
            )
        if code is WarningCode.POLICY_FLAG:
            return (f"A guideline is not met: {desc}", why)
        return (f"Policy sends this to a person: {desc}", why)

    def one(self, code: BlockerCode | WarningCode, subject: str | None) -> tuple[str, str | None]:
        node = self.nodes.get(subject) if subject else None
        if isinstance(node, PolicyResult):
            return self.policy(code, node)
        if code is BlockerCode.LOW_CONFIDENCE:
            conf = self.t.verdict.confidence
            weak = sorted(conf.components, key=lambda c: c.value)[:2]
            parts = "; ".join(f"{c.name} {c.value:.2f}: {c.explanation}" for c in weak)
            return (
                f"The audit's confidence ({conf.overall:.2f}) is below the threshold "
                f"({conf.escalation_threshold:.2f}). Strengthen the weakest parts: {parts}",
                None,
            )
        if code is BlockerCode.UNRESOLVED_REFERENCE:
            return (
                f"You cited {self.name(subject or '?')}, which the auditor could not find: a file "
                "that does not exist, lies outside the project, or could not be read. Cite a "
                "real project file.",
                None,
            )
        if code is BlockerCode.REVIEW_CONCERN or code is WarningCode.REVIEW_CONCERN:
            text = getattr(node, "text", "")
            cites = ", ".join(self.name(c) for c in getattr(node, "cited_ids", ()))
            return (
                "Address the independent reviewer's concern (in the decision or its "
                f"rationale): {text}",
                f"cites {cites}",
            )
        if isinstance(node, ClaimVerification):
            if code is BlockerCode.CLAIM_CONTRADICTED:
                return (
                    f"Correct {self.claim_text(node)}: its own evidence says otherwise.",
                    node.explanation,
                )
            if code is WarningCode.LLM_ONLY_SUPPORT:
                return (
                    f"{self.claim_text(node)} is backed only by a reading of meaning. Quote "
                    "the source verbatim so code can confirm it.",
                    node.explanation,
                )
            advice = _REASON_ADVICE.get(node.reason, "") if node.reason else ""
            return (f"{self.claim_text(node)} is not established. {advice}", node.explanation)
        description = getattr(node, "description", None)
        if code in (BlockerCode.BLOCKING_MISSING_INFO, WarningCode.DEGRADING_MISSING_INFO):
            sources = ", ".join(getattr(node, "suggested_sources", ()) or ())
            where = f" Look in: {sources}." if sources else ""
            return (f"Supply the missing information: {description}{where}", None)
        if code is BlockerCode.MATERIAL_OMISSION:
            return (f"Address a fact you left out: {description}", None)
        if code in (BlockerCode.UNRESOLVED_CONFLICT, BlockerCode.CLAIM_OUTWEIGHED):
            fields = ", ".join(getattr(node, "fields", ()) or ())
            return (
                f"Sources disagree about {fields}. Resolve it: cite the authoritative source, "
                "or explain the disagreement.",
                description,
            )
        return (f"Address the finding {code.value} on {subject}.", description)


def compute_corrections(
    trace: AuditTrace, describe: Describe | None = None
) -> tuple[Correction, ...]:
    """The corrections for a trace's verdict, in verdict order (blockers, then warnings)."""
    b = _Builder(trace, describe)
    vd = trace.verdict
    covered: set[str] = set()
    for blocker in vd.blockers:
        node = b.nodes.get(blocker.subject or "")
        if isinstance(node, PolicyResult) and isinstance(
            b.rules.get(node.rule_id), ClaimIntegrityRule
        ):
            covered.update(node.subject_ids)

    out: list[Correction] = []
    items: Iterable[tuple[BlockerCode | WarningCode, str | None, CorrectionSeverity]] = [
        *(
            (
                x.code,
                x.subject,
                CorrectionSeverity.MUST_FIX
                if x.level is BlockerLevel.BLOCK
                else CorrectionSeverity.SHOULD_FIX,
            )
            for x in vd.blockers
        ),
        *((w.code, w.subject, CorrectionSeverity.CONSIDER) for w in vd.warnings),
    ]
    for code, subject, severity in items:
        if code in _INFORMATIONAL or (subject in covered):
            continue
        instruction, detail = b.one(code, subject)
        out.append(
            Correction(
                id=_cid(trace, code.value, subject),
                severity=severity,
                finding=code.value,
                subject=subject,
                instruction=_clip(instruction),
                detail=_clip(detail) if detail else None,
            )
        )
    return tuple(out)


def correction_problems(corrections: Iterable[Correction], trace: AuditTrace) -> list[str]:
    """Why ``corrections`` are not a faithful set for ``trace`` (empty if they are): each
    must answer a real blocker or warning, with the ID code would give it."""
    real = {(b.code.value, b.subject) for b in trace.verdict.blockers}
    real |= {(w.code.value, w.subject) for w in trace.verdict.warnings}
    errors = []
    for c in corrections:
        if (c.finding, c.subject) not in real:
            errors.append(f"{c.id}: answers {c.finding} on {c.subject}, which is not a finding")
        elif c.id != _cid(trace, c.finding, c.subject):
            errors.append(f"{c.id}: not the ID of the correction for {c.finding} on {c.subject}")
    return errors
