"""The template summarizer: a deterministic, always-valid plain-language summary.

One sentence for the verdict, one per kind of blocker and warning, one for confidence.
Each sentence cites the nodes it is about, so it satisfies every rule an LLM summary
must satisfy (``AuditSummary`` and ``summary_problems``). It is the default summarizer
and the fallback whenever an LLM summary is rejected.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar, Protocol

from core.contracts import (
    AuditSummary,
    AuditTrace,
    BlockerCode,
    SummaryFallback,
    WarningCode,
)
from core.contracts.rationale import CITATION_RE

#: What each blocker means, for a reader who doesn't know the codes.
BLOCKER_TEXT: dict[BlockerCode, str] = {
    BlockerCode.POLICY_DENY: "The proposed action violates a hard policy rule",
    BlockerCode.POLICY_ESCALATE: "Policy requires a person to decide",
    BlockerCode.POLICY_NOT_EVALUABLE: "Some policy rules could not be evaluated",
    BlockerCode.UNRESOLVED_CONFLICT: "Sources disagree and the disagreement could not be settled",
    BlockerCode.CLAIM_OUTWEIGHED: "An agent claim lost to more reliable evidence",
    BlockerCode.BLOCKING_MISSING_INFO: "Information the policy requires is missing",
    BlockerCode.CLAIM_CONTRADICTED: "The cited evidence contradicts an agent claim",
    BlockerCode.MATERIAL_OMISSION: "The agent left out a material fact found in the case file",
    BlockerCode.REVIEW_CONCERN: "The independent reviewer raised a serious concern",
}

WARNING_TEXT: dict[WarningCode, str] = {
    WarningCode.POLICY_FLAG: "A soft policy rule flagged the case",
    WarningCode.POLICY_DENY_AGREED: (
        "A hard rule rules out approval, and the proposed action does not approve"
    ),
    WarningCode.CLAIM_UNSUPPORTED: (
        "Some agent claims could not be established from their citations"
    ),
    WarningCode.LLM_ONLY_SUPPORT: "Some claims are supported only by the LLM check",
    WarningCode.DEGRADING_MISSING_INFO: "Some useful information is missing",
    WarningCode.CONFLICT_RESOLVED: "Sources disagreed, and source reliability settled it",
    WarningCode.REVIEW_CONCERN: "The independent reviewer raised a concern",
}

#: Warning groups (and unresolved references, which are not nodes) longer than this are
#: listed in part ("and N more"); blocker nodes never are, because a summary must cite
#: every blocker subject.
MAX_WARNING_CITES = 8


class Summarizer(Protocol):
    #: ``name@version`` (plus the model, for an LLM), recorded in ComponentVersions.
    @property
    def tag(self) -> str: ...

    def summarize(self, trace: AuditTrace) -> AuditSummary: ...


def _cites(ids: Sequence[str], limit: int | None = None) -> str:
    shown = ids if limit is None else ids[:limit]
    text = ", ".join(f"[{x}]" for x in shown)
    rest = len(ids) - len(shown)
    return text + (f" and {rest} more" if rest else "")


class TemplateSummarizer:
    name: ClassVar[str] = "template_summary"
    version: ClassVar[str] = "1.0.0"

    @property
    def tag(self) -> str:
        return f"{self.name}@{self.version}"

    def summarize(
        self, trace: AuditTrace, fallback_reason: SummaryFallback | None = None
    ) -> AuditSummary:
        p, vd = trace.proposal, trace.verdict
        out = [
            f"The agent proposed to {p.proposed_decision.value.replace('_', ' ')} case "
            f"{trace.case_id} [{p.id}], and the verdict is {vd.code.name} [{vd.id}]."
        ]
        by_code: dict[BlockerCode, list[str]] = {}
        for b in vd.blockers:
            if b.subject is not None:
                by_code.setdefault(b.code, []).append(b.subject)
        for code, subjects in by_code.items():
            if code is BlockerCode.UNRESOLVED_REFERENCE:
                shown = ", ".join(subjects[:MAX_WARNING_CITES])
                rest = len(subjects) - MAX_WARNING_CITES
                more = f" and {rest} more" if rest > 0 else ""
                out.append(
                    f"The agent cited {len(subjects)} record(s) that do not exist in this case "
                    f"({shown}{more}) [{p.id}]."
                )
            else:
                out.append(f"{BLOCKER_TEXT[code]} {_cites(subjects)}.")
        warned: dict[WarningCode, list[str]] = {}
        for w in vd.warnings:
            warned.setdefault(w.code, []).append(w.subject)
        for wcode, subjects in warned.items():
            out.append(f"{WARNING_TEXT[wcode]} {_cites(subjects, MAX_WARNING_CITES)}.")
        conf = vd.confidence
        relation = "below" if conf.below_threshold else "at or above"
        out.append(
            f"Confidence is {conf.overall:.2f} ({conf.calibration.value} score), {relation} "
            f"the threshold of {conf.escalation_threshold:.2f} [{vd.id}]."
        )
        text = " ".join(out)
        return AuditSummary(
            text=text,
            cited_ids=tuple(dict.fromkeys(CITATION_RE.findall(text))),
            generator="template",
            generator_version=self.version,
            fallback_reason=fallback_reason,
        )
