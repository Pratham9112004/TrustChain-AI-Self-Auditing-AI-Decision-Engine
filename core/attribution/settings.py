"""Attribution settings: what errors cost and how policy variants are tried (ADR-042).

One YAML file per kind of decision (``<plugins>/attribution/*.yaml``)::

    attribution: service
    task_kinds: [select_service]
    regret: {wrong_action: 1.0, needless_block: 0.5, needless_escalation: 0.1}
    variants: {steps: [0.025, 0.05, 0.1]}
    admissibility: {min_gain: 1.0, min_changed: 5, z: 1.645}

They live apart from the policy pack on purpose: they never change a verdict, so
changing them must not change the policy pack's version (and with it every trace ID).
A task kind with no file gets the defaults.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError

from core.contracts import RegretCosts, canonical_json
from core.contracts.common import Contract, Slug
from core.contracts.hashing import sha256_hex
from core.strict_yaml import StrictYamlError, read_strict_yaml


class AttributionSettingsError(ValueError):
    """A malformed attribution settings file."""


class VariantSettings(Contract):
    """Which one-rule changes to the policy are tried (each is backtested before use)."""

    steps: tuple[float, ...] = Field(
        default=(0.025, 0.05, 0.1),
        description="Relative moves of a numeric limit, e.g. 0.05 tightens 0.43 to 0.4085.",
    )
    loosen: bool = Field(default=True, description="Also try looser limits (needless blocks).")
    material_guards: bool = Field(
        default=True, description="A rule for each material field no rule reads."
    )
    strengthen_missing: bool = Field(
        default=True, description="Rules that only flag when not evaluable escalate instead."
    )
    harden_soft: bool = Field(default=True, description="Soft rules that only flag escalate.")


class AdmissibilitySettings(Contract):
    """When a policy variant counts as a better policy, not as hindsight."""

    min_gain: float = Field(
        default=1.0,
        ge=0,
        description="Simulator truth: expected regret saved over the history, at least.",
    )
    min_changed: int = Field(
        default=5, ge=1, description="Production: the variant must change this many verdicts."
    )
    z: float = Field(
        default=1.645,
        ge=0,
        description="Production: one-sided z of the mean regret saved per changed verdict.",
    )


class RecommendationSettings(Contract):
    min_cases: int = Field(default=3, ge=1, description="Fewest attributions behind a finding.")
    min_share: float = Field(
        default=0.05, ge=0, le=1, description="Smallest share of the total regret worth a finding."
    )


class AttributionSettings(Contract):
    attribution: Slug = "default"
    task_kinds: tuple[Slug, ...] = ()
    description: str | None = None
    regret: RegretCosts = RegretCosts()
    variants: VariantSettings = VariantSettings()
    admissibility: AdmissibilitySettings = AdmissibilitySettings()
    recommendations: RecommendationSettings = RecommendationSettings()

    @property
    def version(self) -> str:
        return f"{self.attribution}@{sha256_hex(canonical_json(self.model_dump(mode='json')))[:12]}"

    @classmethod
    def from_mapping(cls, data: Any, *, where: str = "attribution settings") -> AttributionSettings:
        if not isinstance(data, Mapping):
            raise AttributionSettingsError(f"{where}: attribution settings must be a mapping")
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise AttributionSettingsError(
                f"{where}: invalid attribution settings:\n{exc}"
            ) from exc

    @classmethod
    def from_yaml(cls, path: str | Path) -> AttributionSettings:
        try:
            data = read_strict_yaml(path)
        except StrictYamlError as exc:
            raise AttributionSettingsError(str(exc)) from exc
        return cls.from_mapping(data, where=str(path))


DEFAULT_SETTINGS = AttributionSettings()


class AttributionRegistry:
    """Attribution settings by task kind; the defaults for a kind with none."""

    def __init__(
        self,
        settings: tuple[AttributionSettings, ...] | list[AttributionSettings] = (),
        default: AttributionSettings = DEFAULT_SETTINGS,
    ) -> None:
        self.default = default
        self._by_kind: dict[str, AttributionSettings] = {}
        for s in settings:
            for kind in s.task_kinds:
                if kind in self._by_kind:
                    raise AttributionSettingsError(
                        f"task kind {kind!r} has attribution settings twice"
                    )
                self._by_kind[kind] = s

    @classmethod
    def from_dir(cls, directory: str | Path) -> AttributionRegistry:
        return cls(
            [AttributionSettings.from_yaml(p) for p in sorted(Path(directory).glob("*.yaml"))]
        )

    def for_task(self, kind: str) -> AttributionSettings:
        return self._by_kind.get(kind, self.default)
