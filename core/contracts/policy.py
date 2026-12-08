"""Declarative policy rules and their evaluation results (ADR-008, ADR-025).

Rules are data, not code, so they can be shipped in policy packs, snapshotted into every
trace, diffed between versions, and evaluated by a deterministic engine that neither the
agent nor an LLM can override (principle 4). A rule is one of five generic kinds, told
apart by ``kind``:

- ``threshold``: a field compared with a constant (``service.cost_share le 0.43``);
- ``required_evidence``: a field must be established by the audit at all;
- ``forbidden``: tools the agent must not call, tool-output sources that must not be in
  the case file, and decisions the agent may not propose on its own;
- ``human_approval``: above a limit a human must decide (fails with ESCALATE only);
- ``source_requirement``: a field must be read from given source types, or from at
  least N distinct sources;
- ``action``: the proposed action (a shell command, a file write) must not match a risky
  pattern: tool, command, paths, leaving the workspace, secrets (ADR-053);
- ``claim_integrity``: no agent claim may be proven false by code: contradicted by the
  deterministic layer, or quoting text its evidence does not contain (ADR-054).

No kind contains domain logic: the field paths, limits, tool names and source types all
come from the pack.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, model_validator

from core.contracts.common import (
    Contract,
    Decision,
    FieldPath,
    NonEmptyText,
    ScalarValue,
    Slug,
    Version,
)
from core.contracts.ids import ClaimId, EvidenceId, GraphNodeId, PolicyResultId, RuleId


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

#: How strongly an effect restricts the decision; used to rank missing information.
EFFECT_WEIGHT: dict[RuleEffect | None, int] = {
    None: 0,
    RuleEffect.FLAG: 1,
    RuleEffect.ESCALATE: 2,
    RuleEffect.DENY: 3,
}


class RuleKind(StrEnum):
    THRESHOLD = "threshold"
    REQUIRED_EVIDENCE = "required_evidence"
    FORBIDDEN = "forbidden"
    HUMAN_APPROVAL = "human_approval"
    SOURCE_REQUIREMENT = "source_requirement"
    ACTION = "action"
    CLAIM_INTEGRITY = "claim_integrity"


#: Kinds that judge the process, not a field: they read no field and name their subjects.
SUBJECT_RULE_KINDS = frozenset({RuleKind.FORBIDDEN, RuleKind.ACTION, RuleKind.CLAIM_INTEGRITY})

#: Kinds that read one field from the audit's usable claims.
FIELD_RULE_KINDS = frozenset(RuleKind) - SUBJECT_RULE_KINDS


class BasePolicyRule(Contract):
    """What every rule kind shares: identity, severity and the effect of each status."""

    id: RuleId
    version: Version
    description: NonEmptyText
    severity: RuleSeverity
    on_fail: RuleEffect
    on_missing: RuleEffect = Field(
        default=RuleEffect.ESCALATE,
        description="Effect when the rule cannot be evaluated (status NOT_EVALUABLE).",
    )

    @property
    def reads(self) -> tuple[str, ...]:
        """Field paths the rule reads from the audit's usable claims."""
        field = getattr(self, "field", None)
        return (field,) if isinstance(field, str) else ()

    @model_validator(mode="after")
    def _severity_fits_effect(self) -> BasePolicyRule:
        if self.severity is RuleSeverity.HARD and self.on_fail is RuleEffect.FLAG:
            raise ValueError(f"rule {self.id}: a hard rule cannot merely FLAG on failure")
        if self.severity is RuleSeverity.SOFT and self.on_fail is RuleEffect.DENY:
            raise ValueError(f"rule {self.id}: a soft rule cannot DENY; make it hard")
        return self


class ThresholdRule(BasePolicyRule):
    """``field <operator> operand``, on every usable value of the field."""

    kind: Literal["threshold"] = "threshold"
    field: FieldPath
    operator: Operator
    operand: ScalarValue | tuple[ScalarValue, ...]
    unit: str | None = Field(
        default=None,
        description="Unit the operand is in. A value in another (or no) unit is not "
        "comparable, so the rule is not evaluable on it; nothing is converted.",
    )

    @model_validator(mode="after")
    def _well_formed(self) -> ThresholdRule:
        op, operand = self.operator, self.operand
        if op in SET_OPERATORS and not isinstance(operand, tuple):
            raise ValueError(f"rule {self.id}: '{op}' needs a list operand")
        if op not in SET_OPERATORS and isinstance(operand, tuple):
            raise ValueError(f"rule {self.id}: '{op}' needs a scalar operand")
        if op in NUMERIC_OPERATORS and (
            isinstance(operand, bool) or not isinstance(operand, int | float)
        ):
            raise ValueError(f"rule {self.id}: '{op}' needs a numeric operand")
        if self.unit is not None and op not in NUMERIC_OPERATORS:
            raise ValueError(f"rule {self.id}: a unit only applies to numeric operators")
        return self


class RequiredEvidenceRule(BasePolicyRule):
    """The audit must establish ``field``: an auditor observation or a SUPPORTED claim.

    It passes or fails, never "not evaluable": absence is exactly what it checks.
    """

    kind: Literal["required_evidence"] = "required_evidence"
    field: FieldPath


class ForbiddenRule(BasePolicyRule):
    """Things the agent must not do. Fails if any listed item is found.

    ``tools`` are matched against the tool calls the agent reports; ``source_types``
    against the sources in the case file, so a forbidden tool whose output was ingested
    is caught even if the agent does not report the call; ``decisions`` against the
    proposed decision (e.g. an agent may not deny on its own).
    """

    kind: Literal["forbidden"] = "forbidden"
    tools: tuple[Slug, ...] = ()
    source_types: tuple[Slug, ...] = ()
    decisions: tuple[Decision, ...] = ()

    @model_validator(mode="after")
    def _forbids_something(self) -> ForbiddenRule:
        if not (self.tools or self.source_types or self.decisions):
            raise ValueError(f"rule {self.id}: forbids nothing (tools, source_types, decisions)")
        for name, items in (
            ("tools", self.tools),
            ("source_types", self.source_types),
            ("decisions", self.decisions),
        ):
            if len(set(items)) != len(items):
                raise ValueError(f"rule {self.id}: {name} lists an item twice")
        return self


class HumanApprovalRule(BasePolicyRule):
    """Above ``above`` (strictly), a human must make the decision: the rule fails with
    ESCALATE. A threshold rule could fail with DENY; this kind cannot."""

    kind: Literal["human_approval"] = "human_approval"
    field: FieldPath
    above: float
    unit: str | None = Field(default=None, description="Unit of ``above``; see ThresholdRule.")

    @model_validator(mode="after")
    def _escalates(self) -> HumanApprovalRule:
        if self.on_fail is not RuleEffect.ESCALATE:
            raise ValueError(f"rule {self.id}: a human-approval rule fails with ESCALATE")
        return self


class SourceRequirementRule(BasePolicyRule):
    """``field`` must be read from at least ``min_sources`` distinct sources, counting only
    sources of ``source_types`` when that list is given."""

    kind: Literal["source_requirement"] = "source_requirement"
    field: FieldPath
    source_types: tuple[Slug, ...] = ()
    min_sources: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def _requires_something(self) -> SourceRequirementRule:
        if not self.source_types and self.min_sources < 2:
            raise ValueError(
                f"rule {self.id}: give source_types or min_sources >= 2; otherwise this is "
                "a required_evidence rule"
            )
        if len(set(self.source_types)) != len(self.source_types):
            raise ValueError(f"rule {self.id}: source_types lists a type twice")
        return self


def _compiles(rule_id: str, patterns: tuple[str, ...], what: str) -> None:
    for p in patterns:
        try:
            re.compile(p)
        except re.error as exc:
            raise ValueError(f"rule {rule_id}: {what} {p!r} does not compile: {exc}") from exc
    if len(set(patterns)) != len(patterns):
        raise ValueError(f"rule {rule_id}: {what}s list an item twice")


class ActionRule(BasePolicyRule):
    """A risky action: fails if the proposed action's tool is covered by ``tools`` (glob
    patterns, case-insensitive; empty = every tool) and any matcher finds something:

    - ``command_patterns``: regular expressions searched in the shell command;
    - ``path_globs``: glob patterns matched against each path the action touches, as
      given, relative to the workspace, and absolute;
    - ``outside_workspace``: a path that normalises outside the workspace, or can't be
      placed at all (``~``, ``$HOME``, a relative path with no working directory);
    - ``secret_patterns``: regular expressions searched in the command and the content
      written (findings never quote the match).

    A proposal without an action passes. The findings are recomputed by the trace.
    """

    kind: Literal["action"] = "action"
    tools: tuple[str, ...] = ()
    command_patterns: tuple[str, ...] = ()
    path_globs: tuple[str, ...] = ()
    outside_workspace: bool = False
    secret_patterns: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _matches_something(self) -> ActionRule:
        if not (
            self.command_patterns
            or self.path_globs
            or self.outside_workspace
            or self.secret_patterns
        ):
            raise ValueError(
                f"rule {self.id}: matches nothing (command_patterns, path_globs, "
                "outside_workspace, secret_patterns)"
            )
        _compiles(self.id, self.command_patterns, "command pattern")
        _compiles(self.id, self.secret_patterns, "secret pattern")
        for name, items in (("tools", self.tools), ("path_globs", self.path_globs)):
            if len(set(items)) != len(items):
                raise ValueError(f"rule {self.id}: {name} lists an item twice")
        return self


class IntegrityCheck(StrEnum):
    """Ways code alone can prove an agent claim false."""

    CONTRADICTED = "contradicted"  # CONTRADICTED by the deterministic layer (never the LLM)
    QUOTE_NOT_FOUND = "quote_not_found"  # quotes text its cited evidence does not contain


class ClaimIntegrityRule(BasePolicyRule):
    """No agent claim may be proven false by code (ADR-054). Fails on every verification
    that matches one of ``checks``; an LLM's contradiction never counts, so the LLM is
    never the only reason a decision is blocked."""

    kind: Literal["claim_integrity"] = "claim_integrity"
    checks: tuple[IntegrityCheck, ...] = Field(
        default=(IntegrityCheck.CONTRADICTED, IntegrityCheck.QUOTE_NOT_FOUND), min_length=1
    )

    @model_validator(mode="after")
    def _unique_checks(self) -> ClaimIntegrityRule:
        if len(set(self.checks)) != len(self.checks):
            raise ValueError(f"rule {self.id}: checks lists an item twice")
        return self


#: One policy rule. JSON/YAML input selects the kind by its ``kind`` key.
PolicyRule = Annotated[
    ThresholdRule
    | RequiredEvidenceRule
    | ForbiddenRule
    | HumanApprovalRule
    | SourceRequirementRule
    | ActionRule
    | ClaimIntegrityRule,
    Field(discriminator="kind"),
]


class PolicyStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    NOT_EVALUABLE = "not_evaluable"  # no usable value, or usable values disagree on it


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
    evidence_ids: tuple[EvidenceId, ...] = Field(
        default=(),
        description="The evidence those claims rest on (recomputed and checked by the trace).",
    )
    subject_ids: tuple[GraphNodeId, ...] = Field(
        default=(),
        description=(
            "Other nodes the rule judged: the proposal, tool calls, sources, or the "
            "verifications a claim-integrity rule found."
        ),
    )
    observed_value: ScalarValue = None
    effect: RuleEffect | None = Field(
        default=None,
        description="Effect applied: None on PASS, else the rule's on_fail/on_missing.",
    )
    explanation: NonEmptyText | None = Field(
        default=None, description="Why the rule got this status, in words."
    )

    @model_validator(mode="after")
    def _consistent(self) -> PolicyResult:
        if self.status is PolicyStatus.PASS and self.effect is not None:
            raise ValueError(f"policy result {self.id}: PASS must not carry an effect")
        if self.status is not PolicyStatus.PASS and self.effect is None:
            raise ValueError(f"policy result {self.id}: {self.status} must carry an effect")
        for name, ids in (
            ("claim_ids", self.claim_ids),
            ("evidence_ids", self.evidence_ids),
            ("subject_ids", self.subject_ids),
        ):
            if len(set(ids)) != len(ids):
                raise ValueError(f"policy result {self.id}: {name} lists an id twice")
        return self
