"""The layered claim verifier (ADR-021); the stage that runs it is ``ClaimVerifier``.

Every agent claim gets exactly one ``ClaimVerification``: SUPPORTED, CONTRADICTED or
UNSUPPORTED (with a coded reason), plus the layer and method that decided it. A claim is
checked only against the evidence *it cites*; disagreement with other evidence is the
conflict detector's question.

Order of checks for one claim (first decisive answer wins):

1. **No resolvable citation** (and not derived): UNSUPPORTED ``no_resolvable_citation``.
   A **quote** claim (field type ``quote``) is then settled by code alone: SUPPORTED if
   the quoted text occurs in a cited excerpt, else UNSUPPORTED ``quote_not_found``.
2. **Derived claim**: the pack must declare its derivation with the same output and input
   fields, every input claim must be SUPPORTED, and the claimed value is compared with the
   auditor's own *derived observation* (``derivation_recompute``).
3. **Field map** (``field_map_match``): the auditor's observations of the claim's field,
   read from the cited evidence. Any contradiction wins over agreement (a citation that
   disagrees with the claim is never outvoted). Excerpts the map assigns to *other*
   fields get no further check: the agent cited the wrong thing.
4. **Claim-guided parse** (``claim_guided_parse``, weaker): for cited excerpts the map
   doesn't cover, look for values of the claim's type. One matching candidate supports;
   a single non-matching candidate contradicts; several non-matching ones are ambiguous.
   The decision quotes the exact span it rests on. It is *not* recorded as an
   observation, because the field label came from the agent.
5. **Free text** (Layer 2): for entities, strings, booleans and free text still open,
   ask the free-text verifier (normally the LLM), whose citations are validated.
6. Otherwise UNSUPPORTED with the most specific reason found.

Finally, a SUPPORTED ruling whose grounds all come from **self-reported** sources (the
pack's ``self_reported_source_types``: text only the agent vouches for, such as a web
page it pasted) becomes UNSUPPORTED ``self_reported_only`` (ADR-052).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from core.contracts import (
    Claim,
    Evidence,
    EvidenceQuote,
    UnsupportedReason,
    VerificationLayer,
    VerificationStatus,
)
from core.verification.freetext import FreeTextVerifier
from core.verification.matching import (
    Agreement,
    Candidate,
    bare_scalar,
    coerce,
    compare,
    date_candidates,
    find_phrase,
    find_quote,
    infer_spec,
    normalize_entity,
    number_candidates,
    parse_boolean,
)
from core.verification.observe import FieldMapReader, observation_id
from core.verification.pack import FieldSpec, FieldType, VerificationPack

if TYPE_CHECKING:  # the engine imports this module; at runtime only the stage needs it
    from core.engine.context import AuditContext

METHOD_VERSION = "1.0.0"

S = VerificationStatus
R = UnsupportedReason
DET = VerificationLayer.DETERMINISTIC


@dataclass(frozen=True)
class Ruling:
    """The verifier's ruling on one claim, before it becomes a ``ClaimVerification``."""

    status: VerificationStatus
    reason: UnsupportedReason | None
    method: str
    explanation: str
    layer: VerificationLayer = DET
    method_version: str = METHOD_VERSION
    observation_ids: tuple[str, ...] = ()
    citations: tuple[EvidenceQuote, ...] = ()


def unsupported(reason: UnsupportedReason, method: str, explanation: str) -> Ruling:
    return Ruling(S.UNSUPPORTED, reason, method, explanation)


@dataclass
class _Excerpt:
    """The outcome of checking a claim against one unmapped excerpt."""

    agreement: Agreement | None  # None: nothing of the claim's type in it
    quote: EvidenceQuote | None = None
    ambiguous: bool = False
    note: str = ""


@dataclass
class _Findings:
    """Why a claim is still open after the deterministic layer, for the final reason."""

    unparseable: list[str] = field(default_factory=list)
    other_field: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _short(text: str, limit: int = 120) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _quote(ev: Evidence, start: int, end: int) -> EvidenceQuote:
    return EvidenceQuote(evidence_id=ev.id, start=start, end=end, quote=ev.content[start:end])


def _candidate_check(
    claim: Claim, spec: FieldSpec, ev: Evidence, cands: list[Candidate]
) -> _Excerpt:
    if not cands:
        return _Excerpt(None, note=f"{ev.id} contains no {spec.type}")
    results = [
        (c, compare(claim.value, c.value, spec, claimed_unit=claim.unit, observed_unit=c.unit))
        for c in cands
    ]
    for c, cmp in results:
        if cmp.agreement is Agreement.AGREE:
            return _Excerpt(Agreement.AGREE, _quote(ev, c.start, c.end), note=cmp.explanation)
    if len(cands) == 1:
        c, cmp = results[0]
        return _Excerpt(Agreement.CONTRADICT, _quote(ev, c.start, c.end), note=cmp.explanation)
    return _Excerpt(
        None, ambiguous=True, note=f"{ev.id} holds {len(cands)} {spec.type}s, none matching"
    )


def claim_guided(claim: Claim, spec: FieldSpec, ev: Evidence) -> _Excerpt:
    """Check ``claim`` against one excerpt no field map covers, by the claim's type."""
    text = ev.content
    t = spec.type
    if t is FieldType.NUMBER:
        return _candidate_check(claim, spec, ev, number_candidates(text))
    if t is FieldType.DATE:
        return _candidate_check(claim, spec, ev, date_candidates(text, spec.date_format))
    if t is FieldType.BOOLEAN:
        word = bare_scalar(text)
        found = parse_boolean(word, spec)
        if found is None:
            return _Excerpt(None, note=f"{ev.id} is not a yes/no value")
        cmp = compare(claim.value, found, spec)
        offset = text.index(word)
        return _Excerpt(cmp.agreement, _quote(ev, offset, offset + len(word)), note=cmp.explanation)
    if t in (FieldType.ENTITY, FieldType.STRING):
        names = [str(claim.value)]
        if t is FieldType.ENTITY:
            key = normalize_entity(str(claim.value))
            for canonical, aliases in sorted(spec.aliases.items()):
                group = [canonical, *aliases]
                if key in {normalize_entity(n) for n in group}:
                    names += group
        for name in names:
            span = find_phrase(text, name)
            if span is not None:
                return _Excerpt(
                    Agreement.AGREE, _quote(ev, *span), note=f"{ev.id} names {text[slice(*span)]!r}"
                )
        return _Excerpt(None, note=f"{ev.id} does not name {claim.value!r}")
    return _Excerpt(None, note=f"{ev.id}: free text needs the free-text verifier")


class ClaimChecker:
    """Verifies the claims of one proposal. Separate from the stage so it can be tested."""

    def __init__(
        self,
        ctx: AuditContext,
        free_text: FreeTextVerifier | None = None,
    ) -> None:
        self.pack: VerificationPack | None = ctx.pack
        self.free_text = free_text
        self.evidence = {e.id: e for e in ctx.evidence}
        self.source_types = {s.id: s.source_type for s in ctx.sources}
        self.observations = ctx.observations
        self.reader = (
            FieldMapReader(self.pack, ctx.sources, ctx.evidence) if self.pack is not None else None
        )
        self.claims = {c.id: c for c in ctx.proposal.claims}
        self.done: dict[str, Ruling] = {}

    # ------------------------------------------------------------------ entry point

    def decide(self, claim: Claim) -> Ruling:
        if claim.id in self.done:
            return self.done[claim.id]
        for parent in claim.derived_from:  # derived claims need their inputs decided first
            self.decide(self.claims[parent])
        if claim.is_derived:
            result = self._derived(claim)
        else:
            cited = [self.evidence[e] for e in claim.evidence_ids if e in self.evidence]
            if not cited:
                result = unsupported(
                    R.NO_RESOLVABLE_CITATION,
                    "no_check",
                    "Cites no evidence the auditor could resolve in this case.",
                )
            elif self.spec_for(claim).type is FieldType.QUOTE:
                result = self._quote(claim, cited)
            else:
                result = self._observed(claim, cited)
        result = self._self_report_check(result)
        self.done[claim.id] = result
        return result

    def _grounds_sources(self, ruling: Ruling) -> set[str]:
        """Source types of the evidence a decisive ruling rests on."""
        evidence = {q.evidence_id for q in ruling.citations}
        obs = {o.id: o for o in self.observations}
        for oid in ruling.observation_ids:
            o = obs.get(oid)
            if o is not None:
                evidence.update(o.evidence_ids)
                for parent in o.derived_from:
                    evidence.update(obs[parent].evidence_ids if parent in obs else ())
        return {
            self.source_types.get(self.evidence[e].provenance.source_id, "")
            for e in evidence
            if e in self.evidence
        }

    def _self_report_check(self, ruling: Ruling) -> Ruling:
        """Self-reported text alone never makes a claim SUPPORTED (ADR-052)."""
        if ruling.status is not S.SUPPORTED or self.pack is None:
            return ruling
        types = self._grounds_sources(ruling)
        if not self.pack.all_self_reported(types):
            return ruling
        return unsupported(
            R.SELF_REPORTED_ONLY,
            "self_report_check",
            "Only self-reported sources back this claim ("
            + ", ".join(sorted(types))
            + "): the agent supplied that text and the auditor could not re-read it. "
            f"Before this check: {_short(ruling.explanation, 600)}",
        )

    # ------------------------------------------------------------------ quote claims

    def _quote(self, claim: Claim, cited: list[Evidence]) -> Ruling:
        """A quote is settled by code: is the quoted text in a cited excerpt?"""
        quote = str(claim.value)
        for ev in cited:
            spans = find_quote(ev.content, quote)
            if spans is not None:
                return Ruling(
                    S.SUPPORTED,
                    None,
                    "verbatim_quote",
                    f"{ev.id} contains the quoted text"
                    + (f" ({len(spans)} fragments, in order)" if len(spans) > 1 else "")
                    + ".",
                    citations=tuple(_quote(ev, a, b) for a, b in spans),
                )
        where = ", ".join(e.id for e in cited)
        return unsupported(
            R.QUOTE_NOT_FOUND,
            "verbatim_quote",
            f"The quoted text {_short(quote)!r} does not occur in the cited evidence ({where}), "
            "even ignoring case, spacing and typographic quote marks.",
        )

    def spec_for(self, claim: Claim) -> FieldSpec:
        declared = self.pack.field(claim.field) if self.pack is not None else None
        return declared or infer_spec(claim.value)

    # ------------------------------------------------------------------ derived claims

    def _derived(self, claim: Claim) -> Ruling:
        m = "derivation_recompute"
        d = self.pack.derivations.get(claim.derivation or "") if self.pack else None
        if d is None:
            return unsupported(
                R.DERIVATION_UNKNOWN,
                m,
                f"No declared derivation {claim.derivation!r} to recompute {claim.field} with.",
            )
        input_fields = sorted(self.claims[p].field for p in claim.derived_from)
        if d.output != claim.field or input_fields != sorted(d.inputs):
            return unsupported(
                R.DERIVATION_UNKNOWN,
                m,
                f"Derivation {claim.derivation} computes {d.output} from {sorted(d.inputs)}, "
                f"but the claim derives {claim.field} from {input_fields}.",
            )
        weak = [p for p in claim.derived_from if self.done[p].status is not S.SUPPORTED]
        if weak:
            return unsupported(
                R.DERIVATION_INPUT_UNSUPPORTED,
                m,
                f"Input claim(s) {weak} are not supported, so the derivation has no "
                "established inputs.",
            )
        recomputed = [
            o
            for o in self.observations
            if o.derivation == claim.derivation and o.field == claim.field
        ]
        if not recomputed:
            return unsupported(
                R.DERIVATION_NOT_RECOMPUTABLE,
                m,
                f"The auditor did not observe every input of {claim.derivation} itself "
                "(or its observations disagree), so it could not recompute the value.",
            )
        # If the inputs' readings disagree there is one derived observation per reading
        # (ADR-026): compare with the one built from the readings that supported the
        # claim's own inputs; if none was, with all of them, and any contradiction wins.
        backing = {o for p in claim.derived_from for o in self.done[p].observation_ids}
        own = [o for o in recomputed if set(o.derived_from) <= backing]
        spec = self.spec_for(claim)
        compared = [
            (o, compare(claim.value, o.value, spec, claimed_unit=claim.unit, observed_unit=o.unit))
            for o in own or recomputed
        ]
        decided = [(o, c) for o, c in compared if c.agreement is not Agreement.UNDECIDED]
        if not decided:
            return unsupported(R.UNPARSEABLE, m, f"Cannot compare: {compared[0][1].explanation}.")
        obs, cmp = next(
            ((o, c) for o, c in decided if c.agreement is Agreement.CONTRADICT), decided[0]
        )
        status = S.SUPPORTED if cmp.agreement is Agreement.AGREE else S.CONTRADICTED
        return Ruling(
            status,
            None,
            m,
            f"Recomputed {claim.derivation} from the auditor's observations: {cmp.explanation}.",
            observation_ids=(obs.id,),
        )

    # ------------------------------------------------------------------ observed claims

    def _observed(self, claim: Claim, cited: list[Evidence]) -> Ruling:
        spec = self.spec_for(claim)
        if spec.type is not FieldType.TEXT and coerce(claim.value, spec) is None:
            return unsupported(
                R.UNPARSEABLE,
                "no_check",
                f"The claimed value {claim.value!r} is not a valid {spec.type}.",
            )
        found = _Findings()
        unmapped: list[Evidence] = []
        open_mapped: list[Evidence] = []  # mapped to this field, but code can't judge it
        agree: list[tuple[str, str]] = []
        contradict: list[tuple[str, str]] = []

        # 3. the field map: the auditor's own reading of each cited excerpt
        for ev in cited:
            readings = self.reader.read(ev) if self.reader is not None else None
            if readings is None:
                unmapped.append(ev)
                continue
            mine = [r for r in readings if r.field == claim.field]
            if not mine:
                found.other_field.append(
                    f"{ev.id} holds {', '.join(sorted({r.field for r in readings}))}"
                )
                continue
            for r in mine:
                if r.value is None:
                    found.unparseable.append(f"{ev.id} reads {r.raw!r}, not a valid {spec.type}")
                    continue
                oid = observation_id(ev.id, claim.field)
                cmp = compare(
                    claim.value, r.value, spec, claimed_unit=claim.unit, observed_unit=r.unit
                )
                if cmp.agreement is Agreement.AGREE:
                    agree.append((oid, cmp.explanation))
                elif cmp.agreement is Agreement.CONTRADICT:
                    contradict.append((oid, cmp.explanation))
                else:
                    open_mapped.append(ev)
        if contradict or agree:
            return self._field_map_decision(claim, agree, contradict)

        # 4. claim-guided parse of excerpts the map doesn't cover
        quotes_for: list[EvidenceQuote] = []
        quotes_against: list[EvidenceQuote] = []
        notes: list[str] = []
        free_text_candidates = list(open_mapped)
        for ev in unmapped:
            res = claim_guided(claim, spec, ev)
            notes.append(res.note)
            if res.agreement is Agreement.AGREE and res.quote:
                quotes_for.append(res.quote)
            elif res.agreement is Agreement.CONTRADICT and res.quote:
                quotes_against.append(res.quote)
            elif res.ambiguous:
                found.ambiguous.append(res.note)
            else:
                free_text_candidates.append(ev)
        if quotes_against:
            return Ruling(
                S.CONTRADICTED,
                None,
                "claim_guided_parse",
                "Read without a field map: " + "; ".join(notes) + ".",
                citations=tuple(quotes_against),
            )
        if quotes_for:
            return Ruling(
                S.SUPPORTED,
                None,
                "claim_guided_parse",
                "Read without a field map: " + "; ".join(notes) + ".",
                citations=tuple(quotes_for),
            )

        # 5. free text: only for types code can't settle by finding a value
        if (
            free_text_candidates
            and spec.type not in (FieldType.NUMBER, FieldType.DATE)
            and self.free_text is not None
        ):
            res = self.free_text.check(claim, spec, tuple(free_text_candidates))
            return Ruling(
                res.status,
                res.reason,
                self.free_text.method,
                res.explanation,
                layer=self.free_text.layer,
                method_version=self.free_text.method_version,
                citations=res.citations,
            )
        if free_text_candidates and spec.type not in (FieldType.NUMBER, FieldType.DATE):
            notes.append("no free-text verifier is configured")
        found.notes = notes
        method = "claim_guided_parse" if unmapped else "field_map_match"
        return self._unsupported(claim, found, method)

    @staticmethod
    def _field_map_decision(
        claim: Claim, agree: list[tuple[str, str]], contradict: list[tuple[str, str]]
    ) -> Ruling:
        if contradict:
            text = "; ".join(e for _, e in contradict)
            if agree:
                text += "; other cited evidence agrees (" + "; ".join(e for _, e in agree) + ")"
            return Ruling(
                S.CONTRADICTED,
                None,
                "field_map_match",
                f"The cited evidence says otherwise: {text}.",
                observation_ids=tuple(dict.fromkeys(o for o, _ in contradict)),
            )
        return Ruling(
            S.SUPPORTED,
            None,
            "field_map_match",
            "The cited evidence agrees: " + "; ".join(e for _, e in agree) + ".",
            observation_ids=tuple(dict.fromkeys(o for o, _ in agree)),
        )

    @staticmethod
    def _unsupported(claim: Claim, found: _Findings, method: str) -> Ruling:
        if found.unparseable:
            return unsupported(
                R.UNPARSEABLE,
                "field_map_match",
                "The cited evidence holds this field, but it can't be read: "
                + "; ".join(found.unparseable)
                + ".",
            )
        if found.other_field and not (found.ambiguous or found.notes):
            return unsupported(
                R.CITATION_OTHER_FIELD,
                "field_map_match",
                f"The cited evidence is about other fields, not {claim.field}: "
                + "; ".join(found.other_field)
                + ".",
            )
        if found.ambiguous:
            return unsupported(
                R.AMBIGUOUS_EXCERPT,
                "claim_guided_parse",
                "Cannot tell which value the citation means: " + "; ".join(found.ambiguous) + ".",
            )
        detail = "; ".join([*found.other_field, *found.notes])
        return unsupported(
            R.CITATION_SILENT,
            method,
            f"The cited evidence does not establish {claim.field} = {claim.value!r}: {detail}.",
        )
