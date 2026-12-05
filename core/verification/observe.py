"""The auditor reads its own observations from evidence through the domain field map.

This is what makes the verifier independent of the agent (ADR-002, ADR-021). The field an
excerpt holds is decided by the *pack* (source type + JSON pointer, or source type + text
pattern), never by the agent's claim. So an agent that cites the "City tax" line for the
expense total is caught: the auditor reads that line as ``expense.city_tax``.

Two kinds of observation (``obs_`` claims):

- **read**: one field read from one evidence item, citing it;
- **derived**: a pack derivation recomputed from read (or earlier derived) observations,
  when every input field is observed and all observations of each input agree.
"""

from __future__ import annotations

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


def derive_observations(
    pack: VerificationPack, observations: list[Claim]
) -> tuple[list[Claim], list[str]]:
    """Recompute the pack's derivations. Returns (derived observations, notes on skips)."""
    pool = list(observations)
    derived: list[Claim] = []
    notes: list[str] = []
    for name, d in pack.derivations_in_order():
        inputs: list[Claim] = []
        values: dict[str, float] = {}
        for f in d.inputs:
            found = sorted((o for o in pool if o.field == f), key=lambda o: o.id)
            if not found:
                notes.append(f"{name}: {f} is not observed")
                break
            spec = pack.fields[f]
            first = found[0]
            if any(
                compare(
                    o.value, first.value, spec, claimed_unit=o.unit, observed_unit=first.unit
                ).agreement
                is not Agreement.AGREE
                for o in found[1:]
            ):
                notes.append(f"{name}: observations of {f} disagree")
                break
            assert isinstance(first.value, int | float)
            inputs.append(first)
            values[f] = float(first.value)
        else:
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
    return derived, notes


def observations_by_evidence(observations: Iterable[Claim]) -> Mapping[str, list[Claim]]:
    out: dict[str, list[Claim]] = {}
    for o in observations:
        for e in o.evidence_ids:
            out.setdefault(e, []).append(o)
    return out
