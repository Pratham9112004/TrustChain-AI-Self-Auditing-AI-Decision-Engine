"""Verification packs: what a kind of decision tells the auditor about its fields (ADR-020).

A pack is *data* (``<plugins>/verification_packs/*.yaml``). The core stays domain-agnostic:
it knows how to compare a number within a tolerance, not what a quoted total is. A pack
declares, for one or more task kinds:

- **fields**: the type of each field path (number, date, entity, boolean, string, text,
  quote),
  its unit, tolerance, entity aliases, boolean vocabulary, and whether it is *material*
  (an agent that leaves it out of its claims has omitted something that matters);
- **sources**: a *field map* per source type -- which JSON pointer or which text pattern
  holds which field. This is how the auditor reads its own observations, independently of
  what the agent says the evidence means;
- **derivations**: named, declarative recomputations (product, quotient, sum, difference)
  that let the auditor check a derived claim such as a converted amount;
- **self_reported_source_types**: source types whose content only the agent vouches for
  (glob patterns such as ``agent.*``). They are kept as evidence, but they can never make
  a claim SUPPORTED on their own (ADR-052).

Every key is checked (unknown keys, unknown operators, fields used but never declared,
options that don't fit the field type are errors), and the pack is versioned by content
hash, so a trace names exactly the pack it was verified with.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from enum import StrEnum
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, ValidationError, field_validator, model_validator

from core.contracts import canonical_json
from core.contracts.common import Contract, FieldPath, ScalarValue, Slug
from core.contracts.evidence import JSON_POINTER
from core.contracts.hashing import sha256_hex
from core.strict_yaml import StrictYamlError, read_strict_yaml


class PackError(ValueError):
    """A malformed verification pack."""


class FieldType(StrEnum):
    NUMBER = "number"
    DATE = "date"  # a calendar day; values are ISO 'YYYY-MM-DD'
    ENTITY = "entity"  # a name (person, company); compared after normalisation + aliases
    BOOLEAN = "boolean"
    STRING = "string"  # a short code or category; normalised equality
    TEXT = "text"  # free text; only the LLM layer can judge it
    QUOTE = "quote"  # text the cited evidence must contain verbatim; only code checks it


class Tolerance(Contract):
    """How far apart two values may be and still agree. Numbers: |a-b| <= abs + rel*|b|."""

    abs: float = Field(default=0.0, ge=0.0)
    rel: float = Field(default=0.0, ge=0.0)
    days: int = Field(default=0, ge=0)


class CompareOp(StrEnum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GE = "ge"
    LT = "lt"
    LE = "le"


ORDERING_OPS = frozenset({CompareOp.GT, CompareOp.GE, CompareOp.LT, CompareOp.LE})


class Condition(Contract):
    op: CompareOp
    value: ScalarValue

    def describe(self) -> str:
        symbol = {"eq": "==", "ne": "!=", "gt": ">", "ge": ">=", "lt": "<", "le": "<="}
        return f"value {symbol[self.op]} {self.value!r}"


class MaterialWhen(Contract):
    when: Condition


class FieldSpec(Contract):
    type: FieldType
    description: str | None = None
    unit: str | None = Field(default=None, description="Default unit, e.g. 'EUR'.")
    tolerance: Tolerance = Tolerance()
    aliases: dict[str, tuple[str, ...]] = Field(
        default_factory=dict, description="Entity: canonical name -> other names for it."
    )
    true_values: tuple[str, ...] = ()
    false_values: tuple[str, ...] = ()
    date_format: str | None = Field(
        default=None, description="strptime format for dates that are otherwise ambiguous."
    )
    material: Literal["always"] | MaterialWhen | None = None

    @model_validator(mode="after")
    def _fits_type(self) -> FieldSpec:
        t = self.type
        if (self.tolerance.abs or self.tolerance.rel) and t is not FieldType.NUMBER:
            raise ValueError(f"abs/rel tolerance only applies to numbers, not {t}")
        if self.tolerance.days and t is not FieldType.DATE:
            raise ValueError(f"a tolerance in days only applies to dates, not {t}")
        if self.aliases and t is not FieldType.ENTITY:
            raise ValueError(f"aliases only apply to entities, not {t}")
        if (self.true_values or self.false_values) and t is not FieldType.BOOLEAN:
            raise ValueError(f"true_values/false_values only apply to booleans, not {t}")
        if self.date_format is not None and t is not FieldType.DATE:
            raise ValueError(f"date_format only applies to dates, not {t}")
        if self.unit is not None and t is not FieldType.NUMBER:
            raise ValueError(f"a unit only applies to numbers, not {t}")
        if t is FieldType.QUOTE and self.material is not None:
            raise ValueError("a quote field cannot be material: it is never observed")
        if isinstance(self.material, MaterialWhen):
            cond = self.material.when
            if cond.op in ORDERING_OPS and t is not FieldType.NUMBER:
                raise ValueError(f"'{cond.op}' conditions only apply to numbers, not {t}")
        return self

    def is_material(self, value: ScalarValue) -> bool:
        """Whether an observed ``value`` makes this field material (see ``material``)."""
        if self.material is None:
            return False
        if self.material == "always":
            return True
        return condition_holds(self.material.when, value)


def condition_holds(cond: Condition, value: ScalarValue) -> bool:
    if cond.op is CompareOp.EQ:
        return value == cond.value
    if cond.op is CompareOp.NE:
        return value != cond.value
    numeric = (int, float)
    if (
        isinstance(value, bool)
        or isinstance(cond.value, bool)
        or not isinstance(value, numeric)
        or not isinstance(cond.value, numeric)
    ):
        return False
    return {
        CompareOp.GT: value > cond.value,
        CompareOp.GE: value >= cond.value,
        CompareOp.LT: value < cond.value,
        CompareOp.LE: value <= cond.value,
    }[cond.op]


JsonPointer = Annotated[str, Field(pattern=JSON_POINTER, max_length=1024)]


class TextRule(Contract):
    """A regex applied to a text excerpt. Group ``value`` is the value; ``unit`` optional."""

    field: FieldPath
    pattern: str

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, pattern: str) -> str:
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"pattern does not compile: {exc}") from exc
        if "value" not in compiled.groupindex:
            raise ValueError("pattern needs a named group 'value'")
        return pattern

    @property
    def regex(self) -> re.Pattern[str]:
        return _compiled(self.pattern)


_CACHE: dict[str, re.Pattern[str]] = {}


def _compiled(pattern: str) -> re.Pattern[str]:
    if pattern not in _CACHE:
        _CACHE[pattern] = re.compile(pattern)
    return _CACHE[pattern]


class JsonRule(Contract):
    """The value at a JSON pointer, optionally with its unit read from another pointer."""

    field: FieldPath
    unit_pointer: JsonPointer | None = None


class SourceMap(Contract):
    text: tuple[TextRule, ...] = ()
    json_: dict[JsonPointer, JsonRule] = Field(default_factory=dict, alias="json")

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    @field_validator("json_", mode="before")
    @classmethod
    def _short_form(cls, value: Any) -> Any:
        """``/amount: quote.total`` is short for ``/amount: {field: quote.total}``."""
        if isinstance(value, Mapping):
            return {k: ({"field": v} if isinstance(v, str) else v) for k, v in value.items()}
        return value


class DerivationOp(StrEnum):
    PRODUCT = "product"
    QUOTIENT = "quotient"  # inputs[0] / inputs[1]
    SUM = "sum"
    DIFFERENCE = "difference"  # inputs[0] - inputs[1]


class Derivation(Contract):
    op: DerivationOp
    inputs: tuple[FieldPath, ...] = Field(min_length=2)
    output: FieldPath
    round: int | None = Field(default=None, ge=0, le=12)

    @model_validator(mode="after")
    def _arity(self) -> Derivation:
        binary = (DerivationOp.QUOTIENT, DerivationOp.DIFFERENCE)
        if self.op in binary and len(self.inputs) != 2:
            raise ValueError(f"{self.op} takes exactly 2 inputs")
        if len(set(self.inputs)) != len(self.inputs):
            raise ValueError("an input field is listed twice")
        if self.output in self.inputs:
            raise ValueError("the output cannot be one of the inputs")
        return self

    def compute(self, values: Mapping[str, float]) -> float | None:
        """The output from input values keyed by field; None if undefined (x / 0)."""
        xs = [float(values[f]) for f in self.inputs]
        if self.op is DerivationOp.PRODUCT:
            out = 1.0
            for x in xs:
                out *= x
        elif self.op is DerivationOp.SUM:
            out = sum(xs)
        elif self.op is DerivationOp.DIFFERENCE:
            out = xs[0] - xs[1]
        else:
            if xs[1] == 0:
                return None
            out = xs[0] / xs[1]
        return round(out, self.round) if self.round is not None else out


class VerificationPack(Contract):
    pack: Slug
    task_kinds: tuple[Slug, ...] = Field(min_length=1)
    description: str | None = None
    fields: dict[FieldPath, FieldSpec] = Field(default_factory=dict)
    sources: dict[Slug, SourceMap] = Field(default_factory=dict)
    derivations: dict[Slug, Derivation] = Field(default_factory=dict)
    self_reported_source_types: tuple[
        Annotated[str, Field(pattern=r"^[a-z*][a-z0-9_.:*-]{0,63}$")], ...
    ] = Field(
        default=(),
        description=(
            "Glob patterns of source types only the agent vouches for (e.g. 'agent.*'). "
            "Evidence from them alone never makes a claim SUPPORTED."
        ),
    )

    @model_validator(mode="after")
    def _references_declared(self) -> VerificationPack:
        errors: list[str] = []
        declared = set(self.fields)
        quotes = {f for f, spec in self.fields.items() if spec.type is FieldType.QUOTE}
        for stype, smap in self.sources.items():
            errors += [
                f"sources.{stype}: quote field {r.field} cannot be read through a field map"
                for r in (*smap.text, *smap.json_.values())
                if r.field in quotes
            ]
            errors += [
                f"sources.{stype}.text: field {r.field} is not declared"
                for r in smap.text
                if r.field not in declared
            ]
            errors += [
                f"sources.{stype}.json[{p}]: field {r.field} is not declared"
                for p, r in smap.json_.items()
                if r.field not in declared
            ]
        outputs: dict[str, str] = {}
        for name, d in self.derivations.items():
            for f in (*d.inputs, d.output):
                spec = self.fields.get(f)
                if spec is None:
                    errors.append(f"derivations.{name}: field {f} is not declared")
                elif spec.type is not FieldType.NUMBER:
                    errors.append(f"derivations.{name}: field {f} is {spec.type}, not a number")
            if d.output in outputs:
                errors.append(
                    f"derivations.{name}: {d.output} is already derived by {outputs[d.output]}"
                )
            outputs[d.output] = name
        if len(set(self.task_kinds)) != len(self.task_kinds):
            errors.append("task_kinds lists a kind twice")
        if errors:
            raise ValueError("; ".join(errors))
        return self

    # ------------------------------------------------------------------ construction

    @classmethod
    def from_mapping(cls, data: Any, *, where: str = "pack") -> VerificationPack:
        if not isinstance(data, Mapping):
            raise PackError(f"{where}: a verification pack must be a mapping")
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise PackError(f"{where}: invalid verification pack:\n{exc}") from exc

    @classmethod
    def from_yaml(cls, path: str | Path) -> VerificationPack:
        try:
            data = read_strict_yaml(path)
        except StrictYamlError as exc:
            raise PackError(str(exc)) from exc
        return cls.from_mapping(data, where=str(path))

    # ------------------------------------------------------------------ lookup

    @property
    def version(self) -> str:
        """``<pack>@<12 hex>``: changes whenever anything in the pack changes."""
        payload = self.model_dump(mode="json", by_alias=True)
        return f"{self.pack}@{sha256_hex(canonical_json(payload))[:12]}"

    def field(self, path: str) -> FieldSpec | None:
        return self.fields.get(path)

    def is_self_reported(self, source_type: str) -> bool:
        """Whether only the agent vouches for sources of this type."""
        return any(fnmatchcase(source_type, p) for p in self.self_reported_source_types)

    def all_self_reported(self, source_types: Iterable[str]) -> bool:
        """True if there is at least one type and every one is self-reported."""
        types = list(source_types)
        return bool(types) and all(self.is_self_reported(t) for t in types)

    def source_map(self, source_type: str) -> SourceMap | None:
        return self.sources.get(source_type)

    def source_types_for(self, field: str) -> tuple[str, ...]:
        """Source types whose field map reads ``field``, sorted: where it can come from."""
        return tuple(
            sorted(
                stype
                for stype, smap in self.sources.items()
                if any(r.field == field for r in (*smap.text, *smap.json_.values()))
            )
        )

    def derivations_in_order(self) -> tuple[tuple[str, Derivation], ...]:
        """Derivations so that every one comes after those producing its inputs."""
        pending = dict(sorted(self.derivations.items()))
        produced_later = {d.output for d in pending.values()}
        ordered: list[tuple[str, Derivation]] = []
        while pending:
            ready = [n for n, d in pending.items() if not (set(d.inputs) & produced_later)]
            if not ready:
                raise PackError(f"pack {self.pack}: derivation cycle among {sorted(pending)}")
            for n in ready:
                ordered.append((n, pending.pop(n)))
            produced_later = {d.output for d in pending.values()}
        return tuple(ordered)


class PackRegistry:
    """Verification packs by task kind. A task kind with no pack gets ``None``."""

    def __init__(self, packs: tuple[VerificationPack, ...] | list[VerificationPack] = ()) -> None:
        self._by_kind: dict[str, VerificationPack] = {}
        for pack in packs:
            pack.derivations_in_order()  # reject cycles up front
            for kind in pack.task_kinds:
                other = self._by_kind.get(kind)
                if other is not None:
                    raise PackError(
                        f"task kind {kind!r} is claimed by {other.pack} and {pack.pack}"
                    )
                self._by_kind[kind] = pack

    @classmethod
    def from_dir(cls, directory: str | Path) -> PackRegistry:
        paths = sorted(Path(directory).glob("*.yaml"))
        return cls([VerificationPack.from_yaml(p) for p in paths])

    def for_task(self, kind: str) -> VerificationPack | None:
        return self._by_kind.get(kind)

    @property
    def packs(self) -> tuple[VerificationPack, ...]:
        seen: dict[str, VerificationPack] = {}
        for pack in self._by_kind.values():
            seen.setdefault(pack.pack, pack)
        return tuple(seen[k] for k in sorted(seen))
