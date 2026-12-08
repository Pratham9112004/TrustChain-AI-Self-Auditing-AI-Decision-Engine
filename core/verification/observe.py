"""The auditor reads its own observations from evidence through the domain field map.

This is what makes the verifier independent of the agent (ADR-002, ADR-021). The field an
excerpt holds is decided by the *pack* (source type + JSON pointer, or source type + text
pattern), never by the agent's claim. So an agent that cites the "Support fee" line for
the quoted total is caught: the auditor reads that line as ``quote.support_fee``.

Two kinds of observation (``obs_`` claims):

- **read**: one field read from one evidence item, citing it;
- **derived**: a pack derivation recomputed from read (or earlier derived) observations,
  when every input field is observed. If the readings of an input disagree, the value is
  derived once per combination of distinct readings (ADR-026): the disagreement then
  reaches the derived field as well, where conflict detection weighs it like any other,
  instead of leaving the derived field with no value at all.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from core.contracts import (
    Claim,
    Evidence,
    IdPrefix,
    JsonPointerSpan,
    Source,
    make_id,
)
from core.contracts.common import ScalarValue
from core.verification.matching import Agreement, coerce, compare
from core.verification.pack import VerificationPack


@dataclass(frozen=True)
class FieldReading:
    """What the field map says one evidence item holds."""

    field: str
    raw: ScalarValue  # the regex group or JSON leaf, as found
    value: ScalarValue  # ``raw`` read as the field's type; None if it can't be
    unit: str | None


def _pointer(ev: Evidence) -> str | None:
    span = ev.provenance.span
    return span.pointer if isinstance(span, JsonPointerSpan) else None


class FieldMapReader:
    """Applies one pack's field map to the evidence of one audit."""

    def __init__(
        self,
        pack: VerificationPack,
        sources: Iterable[Source],
        evidence: Iterable[Evidence],
    ) -> None:
        self.pack = pack
        self._source_type = {s.id: s.source_type for s in sources}
        self._by_pointer: dict[tuple[str, str], Evidence] = {}
        for ev in evidence:
            p = _pointer(ev)
            if p is not None:
                self._by_pointer[(ev.provenance.source_id, p)] = ev

    def _leaf(self, source_id: str, pointer: str) -> ScalarValue:
        ev = self._by_pointer.get((source_id, pointer))
        if ev is None:
            return None
        value = json.loads(ev.content)
        return value if isinstance(value, str | int | float | bool) else None

    def read(self, ev: Evidence) -> tuple[FieldReading, ...] | None:
        """The fields ``ev`` holds per the field map; None if no rule covers it."""
        source_id = ev.provenance.source_id
        smap = self.pack.source_map(self._source_type.get(source_id, ""))
        if smap is None:
            return None
        readings: list[FieldReading] = []
        pointer = _pointer(ev)
        if pointer is not None and (rule := smap.json_.get(pointer)) is not None:
            spec = self.pack.fields[rule.field]
            leaf = json.loads(ev.content)
            raw = leaf if isinstance(leaf, str | int | float | bool) else None
            unit = None
            if rule.unit_pointer is not None:
                u = self._leaf(source_id, rule.unit_pointer)
                unit = u if isinstance(u, str) else None
            readings.append(FieldReading(rule.field, raw, coerce(raw, spec), unit or spec.unit))
        for text_rule in smap.text:
            m = text_rule.regex.search(ev.content)
            if m is None:
                continue
            spec = self.pack.fields[text_rule.field]
            raw = m["value"]
            unit = m.groupdict().get("unit")
            readings.append(
                FieldReading(text_rule.field, raw, coerce(raw, spec), unit or spec.unit)
            )
        first: dict[str, FieldReading] = {}
        for r in readings:
            first.setdefault(r.field, r)  # two rules for one field: the first one wins
        return tuple(first.values()) if first else None


def observation_id(evidence_id: str, field: str) -> str:
    return make_id(IdPrefix.OBSERVATION, evidence_id, field)


def read_observations(reader: FieldMapReader, evidence: Iterable[Evidence]) -> list[Claim]:
    out: list[Claim] = []
    for ev in evidence:
        for r in reader.read(ev) or ():
            if r.value is None:
                continue  # an unreadable value is not an observation; the verifier says so
            out.append(
                Claim(
                    id=observation_id(ev.id, r.field),
                    field=r.field,
                    value=r.value,
                    unit=r.unit,
                    evidence_ids=(ev.id,),
                )
            )
    return out


#: Most combinations of disagreeing readings one derivation is computed for.
MAX_COMBINATIONS = 16


def _distinct_readings(found: list[Claim], spec) -> list[Claim]:
    """One representative (the first by id) per group of agreeing observations, grouped
    greedily against each group's first member, as conflict sides are."""
    groups: list[Claim] = []
    for o in found:
        if not any(
            compare(o.value, g.value, spec, claimed_unit=o.unit, observed_unit=g.unit).agreement
            is Agreement.AGREE
            for g in groups
        ):
            groups.append(o)
    return groups


def _readings_used(o: Claim, by_id: Mapping[str, Claim]) -> set[tuple[str, str]]:
    """(field, observation id) of ``o`` and of everything it was derived from."""
    out = {(o.field, o.id)}
    for parent in o.derived_from:
        out |= _readings_used(by_id[parent], by_id)
    return out


def _consistent(inputs: Iterable[Claim], by_id: Mapping[str, Claim]) -> bool:
    """False if the inputs rest on two different readings of one field (e.g. a ratio
    derived from one budget reading, combined with another budget reading)."""
    seen: dict[str, str] = {}
    for o in inputs:
        for field, oid in _readings_used(o, by_id):
            if seen.setdefault(field, oid) != oid:
                return False
    return True


def derive_observations(
    pack: VerificationPack, observations: list[Claim]
) -> tuple[list[Claim], list[str]]:
    """Recompute the pack's derivations. Returns (derived observations, notes on skips)."""
    pool = list(observations)
    by_id = {o.id: o for o in pool}
    derived: list[Claim] = []
    notes: list[str] = []
    for name, d in pack.derivations_in_order():
        options: list[list[Claim]] = []
        for f in d.inputs:
            found = sorted((o for o in pool if o.field == f), key=lambda o: o.id)
            if not found:
                notes.append(f"{name}: {f} is not observed")
                break
            options.append(_distinct_readings(found, pack.fields[f]))
        else:
            combos = [c for c in itertools.product(*options) if _consistent(c, by_id)]
            if len(combos) > MAX_COMBINATIONS:
                notes.append(f"{name}: more than {MAX_COMBINATIONS} combinations of readings")
                continue
            for inputs in combos:
                values: dict[str, float] = {}
                for f, o in zip(d.inputs, inputs, strict=True):
                    assert isinstance(o.value, int | float)
                    values[f] = float(o.value)
                result = d.compute(values)
                if result is None:
                    notes.append(f"{name}: undefined (division by zero)")
                    continue
                obs = Claim(
                    id=make_id(IdPrefix.OBSERVATION, "derived", name, [o.id for o in inputs]),
                    field=d.output,
                    value=result,
                    unit=pack.fields[d.output].unit,
                    derived_from=tuple(o.id for o in inputs),
                    derivation=name,
                )
                derived.append(obs)
                pool.append(obs)
                by_id[obs.id] = obs
    return derived, notes


def observations_by_evidence(observations: Iterable[Claim]) -> Mapping[str, list[Claim]]:
    out: dict[str, list[Claim]] = {}
    for o in observations:
        for e in o.evidence_ids:
            out.setdefault(e, []).append(o)
    return out
