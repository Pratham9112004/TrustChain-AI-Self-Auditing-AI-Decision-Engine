"""Attribution reports: errors aggregated by cause and source, with recommendations.

Regret is the unit throughout: a cause's regret is the sum, over the attributions, of its
share of each audit's regret. Proposal causes (the agent's errors, including the ones
the auditor caught and that therefore cost no regret) are counted separately.

Recommendations are templates filled from the numbers, never actions: nothing here
changes a policy, a prior or a threshold. Each one names the attributions behind it.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence

from pydantic import Field

from core.attribution.settings import RecommendationSettings
from core.contracts import (
    Concern,
    ErrorAttribution,
    ErrorCategory,
    ReferenceMode,
    VariantBacktest,
)
from core.contracts.attribution import CATEGORY_ORDER
from core.contracts.common import Contract, NonEmptyText, Slug
from core.contracts.ids import TraceId

#: Example audits listed per finding.
MAX_EXAMPLES = 5


class CauseTotal(Contract):
    category: ErrorCategory
    primary: int = Field(ge=0, description="Attributions whose largest cause this is.")
    involved: int = Field(ge=0, description="Attributions with any share of this cause.")
    regret: float = Field(ge=0, description="Sum of this cause's shares of the regret.")
    share: float = Field(ge=0, le=1, description="Of all attributed regret.")


class SourceTotal(Contract):
    source_type: Slug
    category: ErrorCategory
    involved: int = Field(ge=0)
    regret: float = Field(ge=0)
    share: float = Field(ge=0, le=1)


class AgentTotal(Contract):
    agent: str
    wrong_proposals: int = Field(ge=0)
    caught: int = Field(ge=0, description="Wrong proposals the verdict blocked or escalated.")
    by_cause: dict[ErrorCategory, float] = Field(
        default_factory=dict, description="Proposal-cause weight summed over its wrong proposals."
    )


class Recommendation(Contract):
    rank: int = Field(ge=1)
    category: ErrorCategory
    subject: str
    finding: NonEmptyText
    action: NonEmptyText
    cases: int = Field(ge=1)
    regret: float = Field(ge=0)
    share: float = Field(ge=0, le=1)
    examples: tuple[TraceId, ...] = ()


class AttributionReport(Contract):
    mode: ReferenceMode | None
    attributions: int
    total_regret: float
    by_cause: tuple[CauseTotal, ...]
    by_source: tuple[SourceTotal, ...]
    proposal_causes: tuple[CauseTotal, ...]
    agents: tuple[AgentTotal, ...]
    recommendations: tuple[Recommendation, ...]


def _share(x: float, total: float) -> float:
    return round(x / total, 6) if total > 0 else 0.0


def build_report(
    attributions: Sequence[ErrorAttribution],
    *,
    agents: Mapping[str, str] | None = None,
    reliability: Mapping[str, float] | None = None,
    settings: RecommendationSettings | None = None,
) -> AttributionReport:
    """``agents`` maps a trace ID to its agent (``id@version``); ``reliability`` a source
    type to its current learned reliability, quoted in the recommendations."""
    settings = settings or RecommendationSettings()
    agents = agents or {}
    modes = {a.reference_mode for a in attributions}
    total = round(sum(a.regret for a in attributions), 6)

    regret: dict[ErrorCategory, float] = defaultdict(float)
    involved: dict[ErrorCategory, int] = defaultdict(int)
    primary: dict[ErrorCategory, int] = defaultdict(int)
    by_source: dict[tuple[str, ErrorCategory], list[float]] = defaultdict(list)
    p_weight: dict[ErrorCategory, float] = defaultdict(float)
    p_involved: dict[ErrorCategory, int] = defaultdict(int)
    p_primary: dict[ErrorCategory, int] = defaultdict(int)
    for a in attributions:
        verdict = a.of(Concern.VERDICT)
        for cat in {c.category for c in verdict}:
            involved[cat] += 1
        for c in verdict:
            regret[c.category] += c.weight * a.regret
            if c.source_type is not None:
                by_source[(c.source_type, c.category)].append(c.weight * a.regret)
        if a.regret > 0 and a.primary is not None:
            primary[a.primary] += 1
        proposal = a.of(Concern.PROPOSAL)
        for cat in {c.category for c in proposal}:
            p_involved[cat] += 1
        for c in proposal:
            p_weight[c.category] += c.weight
        if proposal:
            top = max(proposal, key=lambda c: c.weight)
            p_primary[top.category] += 1

    by_cause = tuple(
        CauseTotal(
            category=cat,
            primary=primary[cat],
            involved=involved[cat],
            regret=round(regret[cat], 6),
            share=_share(regret[cat], total),
        )
        for cat in CATEGORY_ORDER
        if involved[cat]
    )
    p_total = sum(p_weight.values())
    proposal_causes = tuple(
        CauseTotal(
            category=cat,
            primary=p_primary[cat],
            involved=p_involved[cat],
            regret=round(p_weight[cat], 6),
            share=_share(p_weight[cat], p_total),
        )
        for cat in CATEGORY_ORDER
        if p_involved[cat]
    )
    sources = tuple(
        sorted(
            (
                SourceTotal(
                    source_type=st,
                    category=cat,
                    involved=len(xs),
                    regret=round(sum(xs), 6),
                    share=_share(sum(xs), total),
                )
                for (st, cat), xs in by_source.items()
            ),
            key=lambda s: (-s.regret, s.source_type, s.category),
        )
    )
    agent_totals: dict[str, AgentTotal] = {}
    for a in attributions:
        if not a.proposal_wrong:
            continue
        name = agents.get(a.trace_id, "unknown")
        prev = agent_totals.get(name) or AgentTotal(agent=name, wrong_proposals=0, caught=0)
        causes = dict(prev.by_cause)
        for c in a.of(Concern.PROPOSAL):
            causes[c.category] = round(causes.get(c.category, 0.0) + c.weight, 6)
        agent_totals[name] = AgentTotal(
            agent=name,
            wrong_proposals=prev.wrong_proposals + 1,
            caught=prev.caught + int(a.regret == 0),
            by_cause=causes,
        )
    return AttributionReport(
        mode=modes.pop() if len(modes) == 1 else None,
        attributions=len(attributions),
        total_regret=total,
        by_cause=by_cause,
        by_source=sources,
        proposal_causes=proposal_causes,
        agents=tuple(agent_totals[k] for k in sorted(agent_totals)),
        recommendations=recommend(attributions, total, agents, reliability or {}, settings),
    )


# ---------------------------------------------------------------------- recommendations


class _Finding:
    def __init__(self) -> None:
        self.regret = 0.0
        self.traces: list[str] = []
        self.fields: set[str] = set()
        self.variant: VariantBacktest | None = None
        self.caught = 0

    def add(self, a: ErrorAttribution, regret: float, field: str | None = None) -> None:
        self.regret += regret
        if a.trace_id not in self.traces:
            self.traces.append(a.trace_id)
        if field:
            self.fields.add(field)


def recommend(
    attributions: Sequence[ErrorAttribution],
    total: float,
    agents: Mapping[str, str],
    reliability: Mapping[str, float],
    settings: RecommendationSettings,
) -> tuple[Recommendation, ...]:
    found: dict[tuple[ErrorCategory, str], _Finding] = defaultdict(_Finding)
    for a in attributions:
        for c in a.of(Concern.VERDICT):
            share = c.weight * a.regret
            if c.category in (ErrorCategory.BAD_EVIDENCE, ErrorCategory.UNRESOLVED_CONFLICT):
                found[(c.category, c.source_type or "?")].add(a, share, c.field)
            elif c.category is ErrorCategory.MISSING_EVIDENCE:
                found[(c.category, c.field or "?")].add(a, share, c.field)
            elif c.category is ErrorCategory.POLICY_GAP:
                f = found[(c.category, c.subject or "?")]
                f.add(a, share)
                f.variant = a.policy_variant
            elif c.category is ErrorCategory.AGENT_REASONING_ERROR:
                found[(c.category, agents.get(a.trace_id, c.subject or "?"))].add(a, share)
            else:
                found[(c.category, c.category.value)].add(a, share)
        for c in a.of(Concern.PROPOSAL):
            if c.category is ErrorCategory.AGENT_REASONING_ERROR:
                f = found[(c.category, agents.get(a.trace_id, c.subject or "?"))]
                f.add(a, 0.0)
                f.caught += int(a.regret == 0)

    out: list[tuple[float, Recommendation]] = []
    for (cat, subject), f in found.items():
        n = len(f.traces)
        share = _share(f.regret, total)
        is_agent = cat is ErrorCategory.AGENT_REASONING_ERROR
        if n < settings.min_cases or (share < settings.min_share and not is_agent):
            continue
        finding, action = _text(cat, subject, f, n, share, reliability)
        out.append(
            (
                f.regret,
                Recommendation(
                    rank=1,
                    category=cat,
                    subject=subject,
                    finding=finding,
                    action=action,
                    cases=n,
                    regret=round(f.regret, 6),
                    share=share,
                    examples=tuple(f.traces[:MAX_EXAMPLES]),
                ),
            )
        )
    order = {c: i for i, c in enumerate(CATEGORY_ORDER)}
    out.sort(key=lambda x: (-x[0], -x[1].cases, order[x[1].category], x[1].subject))
    return tuple(r.model_copy(update={"rank": i}) for i, (_, r) in enumerate(out, start=1))


def _text(
    cat: ErrorCategory,
    subject: str,
    f: _Finding,
    n: int,
    share: float,
    reliability: Mapping[str, float],
) -> tuple[str, str]:
    cost = f"{f.regret:.2f} regret ({share:.0%} of the total)"
    fields = ", ".join(sorted(f.fields)) or "its fields"
    rel = reliability.get(subject)
    rel_text = f" Its learned reliability is now {rel:.2f}." if rel is not None else ""
    if cat is ErrorCategory.BAD_EVIDENCE:
        return (
            f"{subject} stated wrong values ({fields}) in {n} audits that cost {cost}, and no "
            f"other source in those cases had the true value.{rel_text}",
            f"Require a second, independent source for {fields} (a source_requirement rule "
            f"with min_sources: 2), and review the {subject} feed.",
        )
    if cat is ErrorCategory.UNRESOLVED_CONFLICT:
        return (
            f"Conflicts on {fields} were settled toward a wrong {subject} value (or left open) "
            f"in {n} audits that cost {cost}; another source had the truth.{rel_text}",
            f"Lower the weight of {subject} for {fields} or raise conflicts.min_margin so these "
            "conflicts go to a person; source reliability learning already discounts it.",
        )
    if cat is ErrorCategory.MISSING_EVIDENCE:
        return (
            f"{subject} was missing from the case file in {n} audits that cost {cost}; the "
            "outcome showed it mattered.",
            f"Require {subject} (a required_evidence rule that escalates when it is missing), "
            "or have the source always report it.",
        )
    if cat is ErrorCategory.POLICY_GAP:
        v = f.variant
        backtest = (
            f" Over {v.history} judged audits it saves {v.gain:g} regret and changes "
            f"{v.changed} verdict(s) ({v.estimator.value} regret)."
            if v is not None
            else ""
        )
        what = v.description if v is not None else subject
        return (
            f"The policy variant '{what}' would have prevented {n} errors costing {cost}."
            + backtest,
            f"Review the rule ({what}) with the policy owner. Nothing is changed automatically.",
        )
    if cat is ErrorCategory.AGENT_REASONING_ERROR:
        caught = (
            "all caught by the auditor, so no regret"
            if f.caught == n
            else f"{f.caught} caught by the auditor; the rest cost {cost}"
        )
        return (
            f"{subject} proposed a wrong decision for reasons of its own in {n} audits ({caught}).",
            f"Send these cases to the owner of {subject} and add them to its regression tests.",
        )
    if cat is ErrorCategory.MISCALIBRATION:
        return (
            f"In {n} audits costing {cost}, the raw confidence score and the calibrated "
            "probability (fitted on outcomes) fell on opposite sides of the threshold.",
            "Gate on the calibrated probability instead of the raw score (the calibrated "
            "threshold is recorded in each attribution).",
        )
    return (
        f"{n} audits costing {cost} had no avoidable cause: correct evidence, no better "
        "policy in the backtest, a well-calibrated gate.",
        "No action: this is the residual error rate of the decision itself.",
    )
