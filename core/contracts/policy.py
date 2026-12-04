"""Declarative policy rules and their evaluation results (ADR-008).

Rules are data (field, operator, operand), not code, so they can be shipped in policy
packs, snapshotted into every trace, diffed between versions, and evaluated by a
deterministic engine that neither the agent nor an LLM can override (principle 3).
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, model_validator

from core.contracts.common import Contract, FieldPath, NonEmptyText, ScalarValue, Version
from core.contracts.ids import ClaimId, PolicyResultId, RuleId


class Operator(StrEnum):
    LT = "lt"
    LE = "le"
    GT = "gt"
    GE = "ge"
    EQ = "eq"
    NE = "ne"
    IN = "in"
    NOT_IN = "not_in"


NUMERIC_OPERATORS = frozenset({Operator.LT, Operator.LE, Operator.GT, Operator.GE})
SET_OPERATORS = frozenset({Operator.IN, Operator.NOT_IN})


class RuleSeverity(StrEnum):
    HARD = "hard"  # a constraint: failing it blocks approval
    SOFT = "soft"  # a guideline: failing it is flagged and lowers confidence


class RuleEffect(StrEnum):
    DENY = "deny"
    ESCALATE = "escalate"
    FLAG = "flag"  # recorded, lowers confidence, does not by itself block approval


BLOCKING_EFFECTS = frozenset({RuleEffect.DENY, RuleEffect.ESCALATE})


class PolicyRule(Contract):
    id: RuleId
    version: Version
    description: NonEmptyText
    field: FieldPath
    operator: Operator
    operand: ScalarValue | tuple[ScalarValue, ...]
    severity: RuleSeverity
    on_fail: RuleEffect
    on_missing: RuleEffect = Field(
        default=RuleEffect.ESCALATE,
        description="Effect when the field has no usable claim (rule NOT_EVALUABLE).",
    )

    @model_validator(mode="after")
    def _well_formed(self) -> PolicyRule:
        op, operand = self.operator, self.operand
        if op in SET_OPERATORS and not isinstance(operand, tuple):
            raise ValueError(f"rule {self.id}: '{op}' needs a list operand")
        if op not in SET_OPERATORS and isinstance(operand, tuple):
            raise ValueError(f"rule {self.id}: '{op}' needs a scalar operand")
        if op in NUMERIC_OPERATORS and (
            isinstance(operand, bool) or not isinstance(operand, int | float)
        ):
            raise ValueError(f"rule {self.id}: '{op}' needs a numeric operand")
        if self.severity is RuleSeverity.HARD and self.on_fail is RuleEffect.FLAG:
            raise ValueError(f"rule {self.id}: a hard rule cannot merely FLAG on failure")
        if self.severity is RuleSeverity.SOFT and self.on_fail is RuleEffect.DENY:
            raise ValueError(f"rule {self.id}: a soft rule cannot DENY; make it hard")
        return self


class PolicyStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    NOT_EVALUABLE = "not_evaluable"  # no usable claim for the rule's field


class PolicyResult(Contract):
    id: PolicyResultId
    rule_id: RuleId
    rule_version: Version
    status: PolicyStatus
    claim_ids: tuple[ClaimId, ...] = Field(
        default=(),
        description=(
            "Claims the rule was evaluated on: auditor observations or SUPPORTED agent "
            "claims only (checked by the trace)."
        ),
    )
    observed_value: ScalarValue = None
    effect: RuleEffect | None = Field(
        default=None,
        description="Effect applied: None on PASS, else the rule's on_fail/on_missing.",
    )

    @model_validator(mode="after")
    def _consistent(self) -> PolicyResult:
        if self.status is PolicyStatus.PASS and self.effect is not None:
            raise ValueError(f"policy result {self.id}: PASS must not carry an effect")
        if self.status is not PolicyStatus.PASS and self.effect is None:
            raise ValueError(f"policy result {self.id}: {self.status} must carry an effect")
        if self.status is not PolicyStatus.NOT_EVALUABLE and not self.claim_ids:
            raise ValueError(f"policy result {self.id}: an evaluated rule must cite its claims")
        return self
