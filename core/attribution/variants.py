"""Policy variants and their backtest over the outcome history (ADR-042).

A **policy gap** is claimed only when a *better policy* would have prevented the error:
a one-rule change that, replayed over every other judged audit, saves more regret than
it costs. Without that test any error would be a policy gap ("blocking everything
prevents it"). Variants are generated from the packs, never written by hand:

- **threshold moves**: each numeric limit (threshold rules, human-approval limits) moved
  by each configured step, tighter (``threshold_too_loose``) and, optionally, looser
  (``threshold_too_strict``, for needless blocks);
- **material guards**: a rule for each field the verification pack calls material but
  no rule reads: escalate when the field is material (``material_field_unguarded``);
- **missing-effect**: a rule that only flags when it cannot be evaluated escalates
  instead (``missing_effect_too_weak``);
- **hardening**: a soft rule that only flags escalates instead (``soft_rule_too_weak``).

Backtest estimators: in a simulator the true probability that each historical proposal
was right is known, so a variant is scored by **expected** regret (no outcome noise) and
must save at least ``min_gain``. In production it is scored by **realized** regret and
must change at least ``min_changed`` verdicts with a one-sided z of at least ``z`` on the
regret saved per changed verdict.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from core.attribution.settings import AdmissibilitySettings, VariantSettings
from core.contracts import (
    AuditTrace,
    CauseDetail,
    Estimator,
    HumanApprovalRule,
    Operator,
    PolicyRule,
    RegretCosts,
    RuleEffect,
    RuleSeverity,
    ThresholdRule,
    VariantBacktest,
    VerdictCode,
)
from core.contracts.policy import NUMERIC_OPERATORS
from core.policy.pack import PolicyPack
from core.verification.pack import CompareOp, MaterialWhen, VerificationPack

#: z is capped so a variant with no spread in its savings stays a finite number.
Z_CAP = 99.0

#: Version tag of rules a variant adds or changes.
VARIANT_RULE_VERSION = "0.0.0-variant"

_NEGATE = {
    CompareOp.EQ: Operator.NE,
    CompareOp.NE: Operator.EQ,
    CompareOp.GT: Operator.LE,
    CompareOp.GE: Operator.LT,
    CompareOp.LT: Operator.GE,
    CompareOp.LE: Operator.GT,
}


@dataclass(frozen=True)
class PolicyVariant:
    id: str
    rule_id: str
    detail: CauseDetail
    description: str
    rule: PolicyRule  # the new or changed rule
    adds: bool = False  # True: a new rule; False: replaces the rule with the same ID

    def apply(self, rules: Sequence[PolicyRule]) -> tuple[PolicyRule, ...] | None:
        """The rule set with this variant applied; None if it does not apply to it."""
        if self.adds:
            if any(r.id == self.rule_id for r in rules):
                return None
            return (*rules, self.rule)
        if not any(r.id == self.rule_id for r in rules):
            return None
        return tuple(self.rule if r.id == self.rule_id else r for r in rules)


def _moved(value: float, step: float, up: bool, integral: bool) -> float:
    delta = step * abs(value) if value != 0 else step
    out = value + delta if up else value - delta
    if integral:
        return float(math.ceil(out) if up else math.floor(out))
    return round(out, 6)


def _step_tag(step: float) -> str:
    return f"{step:g}"


def _threshold_variants(rule: ThresholdRule, settings: VariantSettings) -> list[PolicyVariant]:
    if rule.operator not in NUMERIC_OPERATORS or not isinstance(rule.operand, int | float):
        return []
    integral = isinstance(rule.operand, int) and not isinstance(rule.operand, bool)
    # "le/lt" pass below the limit: tightening lowers it. "ge/gt": tightening raises it.
    tight_up = rule.operator in (Operator.GE, Operator.GT)
    out: list[PolicyVariant] = []
    for step in settings.steps:
        for tighter in (True, False) if settings.loosen else (True,):
            up = tight_up if tighter else not tight_up
            new = _moved(float(rule.operand), step, up, integral)
            operand: int | float = int(new) if integral else new
            if operand == rule.operand:
                continue
            kind = "tighten" if tighter else "loosen"
            out.append(
                PolicyVariant(
                    id=f"{kind}:{rule.id}:{_step_tag(step)}",
                    rule_id=rule.id,
                    detail=(
                        CauseDetail.THRESHOLD_TOO_LOOSE
                        if tighter
                        else CauseDetail.THRESHOLD_TOO_STRICT
                    ),
                    description=(
                        f"{rule.id}: {rule.field} {rule.operator.value} {operand} "
                        f"instead of {rule.operand}"
                    ),
                    rule=rule.model_copy(
                        update={"operand": operand, "version": VARIANT_RULE_VERSION}
                    ),
                )
            )
    return out


def _approval_variants(rule: HumanApprovalRule, settings: VariantSettings) -> list[PolicyVariant]:
    out: list[PolicyVariant] = []
    for step in settings.steps:
        for tighter in (True, False) if settings.loosen else (True,):
            above = _moved(rule.above, step, not tighter, False)
            kind = "tighten" if tighter else "loosen"
            out.append(
                PolicyVariant(
                    id=f"{kind}:{rule.id}:{_step_tag(step)}",
                    rule_id=rule.id,
                    detail=(
                        CauseDetail.THRESHOLD_TOO_LOOSE
                        if tighter
                        else CauseDetail.THRESHOLD_TOO_STRICT
                    ),
                    description=f"{rule.id}: a person decides above {above:g} instead of "
                    f"{rule.above:g}",
                    rule=rule.model_copy(update={"above": above, "version": VARIANT_RULE_VERSION}),
                )
            )
    return out


def _guard_variants(policy: PolicyPack, pack: VerificationPack) -> list[PolicyVariant]:
    read = {f for r in policy.rules for f in r.reads}
    out: list[PolicyVariant] = []
    for name, spec in sorted(pack.fields.items()):
        if name in read or not isinstance(spec.material, MaterialWhen):
            continue
        cond = spec.material.when
        rule_id = f"rule_{policy.pack}.guard_{name.replace('.', '_')}"
        rule = ThresholdRule(
            id=rule_id,
            version=VARIANT_RULE_VERSION,
            description=f"Escalate when {name} is material ({cond.describe()}).",
            severity=RuleSeverity.HARD,
            on_fail=RuleEffect.ESCALATE,
            on_missing=RuleEffect.FLAG,
            field=name,
            operator=_NEGATE[cond.op],
            operand=cond.value,
        )
        out.append(
            PolicyVariant(
                id=f"guard:{name}",
                rule_id=rule_id,
                detail=CauseDetail.MATERIAL_FIELD_UNGUARDED,
                description=f"a new rule escalating when {name} is material ({cond.describe()})",
                rule=rule,
                adds=True,
            )
        )
    return out


def generate_variants(
    policy: PolicyPack | None, pack: VerificationPack | None, settings: VariantSettings
) -> tuple[PolicyVariant, ...]:
    """Every one-rule variant of ``policy`` the settings ask for, in a fixed order."""
    if policy is None:
        return ()
    out: list[PolicyVariant] = []
    for rule in policy.rules:
        if isinstance(rule, ThresholdRule):
            out += _threshold_variants(rule, settings)
        elif isinstance(rule, HumanApprovalRule):
            out += _approval_variants(rule, settings)
        if settings.strengthen_missing and rule.reads and rule.on_missing is RuleEffect.FLAG:
            out.append(
                PolicyVariant(
                    id=f"missing:{rule.id}",
                    rule_id=rule.id,
                    detail=CauseDetail.MISSING_EFFECT_TOO_WEAK,
                    description=f"{rule.id} escalates when it cannot be evaluated",
                    rule=rule.model_copy(
                        update={
                            "on_missing": RuleEffect.ESCALATE,
                            "version": VARIANT_RULE_VERSION,
                        }
                    ),
                )
            )
        if (
            settings.harden_soft
            and rule.severity is RuleSeverity.SOFT
            and rule.on_fail is RuleEffect.FLAG
        ):
            out.append(
                PolicyVariant(
                    id=f"harden:{rule.id}",
                    rule_id=rule.id,
                    detail=CauseDetail.SOFT_RULE_TOO_WEAK,
                    description=f"{rule.id} becomes hard and escalates when it fails",
                    rule=rule.model_copy(
                        update={
                            "severity": RuleSeverity.HARD,
                            "on_fail": RuleEffect.ESCALATE,
                            "version": VARIANT_RULE_VERSION,
                        }
                    ),
                )
            )
    if settings.material_guards and pack is not None:
        out += _guard_variants(policy, pack)
    seen: set[str] = set()
    unique = []
    for v in out:
        if v.id not in seen and len(v.id) <= 64:
            seen.add(v.id)
            unique.append(v)
    return tuple(unique)


# ---------------------------------------------------------------------- backtest


@dataclass(frozen=True)
class HistoryCase:
    """A judged audit the variants are replayed on."""

    trace: AuditTrace
    proposal_correct: bool
    p_correct: float | None = None  # the true probability, in a simulator


@dataclass
class VariantScores:
    """A variant's regret saved on each historical audit (by trace ID)."""

    variant: PolicyVariant
    estimator: Estimator
    saved: dict[str, float] = field(default_factory=dict)
    changed: dict[str, bool] = field(default_factory=dict)

    def summary(
        self, settings: AdmissibilitySettings, exclude: str | None = None
    ) -> VariantBacktest:
        ids = [t for t in self.saved if t != exclude]
        gain = sum(self.saved[t] for t in ids)
        changed = [t for t in ids if self.changed[t]]
        z: float | None = None
        if self.estimator is Estimator.EXPECTED:
            admissible = bool(changed) and gain >= settings.min_gain
        else:
            d = [self.saved[t] for t in changed]
            if len(d) >= 2:
                mean = sum(d) / len(d)
                sd = math.sqrt(sum((x - mean) ** 2 for x in d) / (len(d) - 1))
                if sd == 0:
                    z = math.copysign(Z_CAP, mean) if mean != 0 else 0.0
                else:
                    z = max(-Z_CAP, min(Z_CAP, mean / (sd / math.sqrt(len(d)))))
                z = round(z, 6)
            admissible = (
                len(changed) >= settings.min_changed
                and gain > 0
                and z is not None
                and z >= settings.z
            )
        return VariantBacktest(
            variant=self.variant.id,
            rule_id=self.variant.rule_id,
            detail=self.variant.detail,
            description=self.variant.description,
            estimator=self.estimator,
            history=len(ids),
            changed=len(changed),
            gain=round(gain, 6),
            z=z,
            admissible=admissible,
        )


def backtest(
    variants: Sequence[PolicyVariant],
    history: Sequence[HistoryCase],
    rerun: Callable[[AuditTrace, PolicyVariant, tuple[PolicyRule, ...]], VerdictCode],
    costs: Mapping[str, RegretCosts],
) -> dict[str, VariantScores]:
    """Replay every variant on every historical audit it applies to.

    ``rerun(trace, variant, rules)`` replays one audit under the variant's rule set and
    returns its verdict;
    ``costs`` maps a task kind to its regret costs. The expected-regret estimator is used
    when every case knows its true probability, the realized one otherwise.
    """
    estimator = (
        Estimator.EXPECTED
        if history and all(h.p_correct is not None for h in history)
        else Estimator.REALIZED
    )
    out = {v.id: VariantScores(v, estimator) for v in variants}
    for h in history:
        kind = h.trace.proposal.task.kind
        c = costs.get(kind) or RegretCosts()
        base_code = h.trace.verdict.code
        for v in variants:
            rules = v.apply(h.trace.policy_rules)
            if rules is None:
                continue
            code = rerun(h.trace, v, rules)

            def regret(vc: VerdictCode, h: HistoryCase = h, c: RegretCosts = c) -> float:
                if estimator is Estimator.EXPECTED:
                    assert h.p_correct is not None
                    return c.expected(vc, h.p_correct)
                return c.regret(vc, h.proposal_correct)

            out[v.id].saved[h.trace.trace_id] = round(regret(base_code) - regret(code), 6)
            out[v.id].changed[h.trace.trace_id] = gate(code) is not gate(base_code)
    return out


def gate(code: VerdictCode) -> VerdictCode:
    """Whether the action runs, is blocked or goes to a person (warnings do not matter)."""
    return VerdictCode.ALLOW if code is VerdictCode.ALLOW_WITH_WARNINGS else code
