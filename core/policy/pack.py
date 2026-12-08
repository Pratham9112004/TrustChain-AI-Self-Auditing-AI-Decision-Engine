"""Policy packs: the rules for a kind of decision, as validated YAML (ADR-025).

A pack is data (``<plugins>/policy_packs/*.yaml``)::

    pack: component
    task_kinds: [adopt_component]
    conflicts: {min_margin: 0.5}      # optional: how clear a reliability vote must be
    confidence:                       # optional (ADR-029)
      escalation_threshold: 0.5       #   below this, LOW_CONFIDENCE blocks approval
      weights: {source_reliability: 0.5}   # exponents; unnamed components keep defaults
    rules:
      - id: rule_component.max_total
        kind: threshold
        version: 1.0.0
        ...

Every rule is a ``PolicyRule`` contract (five generic kinds), so a malformed rule is
rejected when the pack loads, not when a case happens to reach it. Rule IDs are
namespaced by the pack (``rule_<pack>.<name>``) so two packs can never mint the same
rule. The pack is versioned by content hash, and every trace names the version it was
evaluated with, along with a snapshot of the rules themselves.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError, model_validator

from core.contracts import BasePolicyRule, ComponentName, PolicyRule, canonical_json
from core.contracts.common import Contract, Probability, Slug
from core.contracts.confidence import DEFAULT_ESCALATION_THRESHOLD, DEFAULT_WEIGHTS
from core.contracts.hashing import sha256_hex
from core.strict_yaml import StrictYamlError, read_strict_yaml

#: Default share margin a reliability vote needs to resolve a conflict (ADR-026).
DEFAULT_MIN_MARGIN = 0.5


class PolicyPackError(ValueError):
    """A malformed policy pack."""


class ConflictSettings(Contract):
    min_margin: Probability = Field(
        default=DEFAULT_MIN_MARGIN,
        description="A conflict is resolved only if the strongest side's share beats the "
        "runner-up's by at least this much.",
    )


class ConfidenceSettings(Contract):
    escalation_threshold: Probability = Field(
        default=DEFAULT_ESCALATION_THRESHOLD,
        description="Confidence below this blocks approval (LOW_CONFIDENCE).",
    )
    weights: dict[ComponentName, float] = Field(
        default_factory=dict,
        description="Exponent per confidence component; components not named keep the "
        "default. 0 records a component without letting it count.",
    )

    @model_validator(mode="after")
    def _finite_non_negative(self) -> ConfidenceSettings:
        bad = sorted(k for k, w in self.weights.items() if not 0 <= w < float("inf"))
        if bad:
            raise ValueError(f"confidence weights must be finite and >= 0: {bad}")
        return self

    def weight_map(self) -> dict[str, float]:
        """Every component's exponent: the defaults, overridden by this pack."""
        return {k.value: self.weights.get(k, w) for k, w in DEFAULT_WEIGHTS.items()}


class PolicyPack(Contract):
    pack: Slug
    task_kinds: tuple[Slug, ...] = Field(min_length=1)
    description: str | None = None
    conflicts: ConflictSettings = ConflictSettings()
    confidence: ConfidenceSettings = ConfidenceSettings()
    rules: tuple[PolicyRule, ...] = ()

    @model_validator(mode="after")
    def _well_formed(self) -> PolicyPack:
        errors: list[str] = []
        ids = [r.id for r in self.rules]
        errors += [
            f"rule {i} is listed twice" for i in sorted({i for i in ids if ids.count(i) > 1})
        ]
        prefix = f"rule_{self.pack}."
        errors += [
            f"rule {i} must be namespaced as {prefix}<name>"
            for i in ids
            if not i.startswith(prefix)
        ]
        if len(set(self.task_kinds)) != len(self.task_kinds):
            errors.append("task_kinds lists a kind twice")
        if errors:
            raise ValueError("; ".join(errors))
        return self

    # ------------------------------------------------------------------ construction

    @classmethod
    def from_mapping(cls, data: Any, *, where: str = "policy pack") -> PolicyPack:
        if not isinstance(data, Mapping):
            raise PolicyPackError(f"{where}: a policy pack must be a mapping")
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise PolicyPackError(f"{where}: invalid policy pack:\n{exc}") from exc

    @classmethod
    def from_yaml(cls, path: str | Path) -> PolicyPack:
        try:
            data = read_strict_yaml(path)
        except StrictYamlError as exc:
            raise PolicyPackError(str(exc)) from exc
        return cls.from_mapping(data, where=str(path))

    # ------------------------------------------------------------------ lookup

    @property
    def version(self) -> str:
        """``<pack>@<12 hex>``: changes whenever any rule or setting changes."""
        payload = self.model_dump(mode="json")
        return f"{self.pack}@{sha256_hex(canonical_json(payload))[:12]}"

    def rule(self, rule_id: str) -> BasePolicyRule | None:
        return next((r for r in self.rules if r.id == rule_id), None)

    def unknown_fields(self, declared: set[str] | frozenset[str]) -> list[str]:
        """Rules that read a field the domain does not declare (they could never pass)."""
        return [
            f"{r.id} reads {f}, which the verification pack does not declare"
            for r in self.rules
            for f in r.reads
            if f not in declared
        ]


class PolicyRegistry:
    """Policy packs by task kind. A task kind with no pack gets ``None``."""

    def __init__(self, packs: tuple[PolicyPack, ...] | list[PolicyPack] = ()) -> None:
        self._by_kind: dict[str, PolicyPack] = {}
        for pack in packs:
            for kind in pack.task_kinds:
                other = self._by_kind.get(kind)
                if other is not None:
                    raise PolicyPackError(
                        f"task kind {kind!r} is claimed by {other.pack} and {pack.pack}"
                    )
                self._by_kind[kind] = pack

    @classmethod
    def from_dir(cls, directory: str | Path) -> PolicyRegistry:
        paths = sorted(Path(directory).glob("*.yaml"))
        return cls([PolicyPack.from_yaml(p) for p in paths])

    def for_task(self, kind: str) -> PolicyPack | None:
        return self._by_kind.get(kind)

    @property
    def packs(self) -> tuple[PolicyPack, ...]:
        seen: dict[str, PolicyPack] = {}
        for pack in self._by_kind.values():
            seen.setdefault(pack.pack, pack)
        return tuple(seen[k] for k in sorted(seen))
