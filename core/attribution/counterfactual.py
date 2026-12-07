"""Counterfactual replays: re-run part of a stored audit with changed inputs (ADR-041).

A counterfactual replay is the audit's own stages, run again from a stored trace, with
one or more inputs changed:

- **evidence**: an excerpt rewritten to state the true value, or an excerpt the source
  did not contain supplied (changes start the replay at ``observe``);
- **proposal**: a re-run or reference agent's proposal (also from ``observe``);
- **policy rules**: a policy variant (from ``detect_conflicts``, the first stage that
  reads the rules: they decide which fields are decisive);
- **confidence threshold** (from ``assess_confidence``).

Everything before the starting stage is taken from the trace as stored, and the replay
stops at ``decide``: no trace is assembled, nothing is stored or logged. A replay with
nothing changed reproduces the stored verdict (checked by the engine before it trusts
any counterfactual).

Interventions edit excerpts through the domain's verification pack (the same field map
the auditor reads them with), so no domain knowledge is needed here: a JSON leaf is
replaced by the true value, a text excerpt has the matched value rewritten in place.
The rewritten excerpt keeps its evidence ID, so the agent's citations still resolve to it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace

from core.contracts import (
    AuditTrace,
    DecisionProposal,
    Evidence,
    ExtractionMethod,
    IdPrefix,
    JsonPointerSpan,
    PolicyRule,
    Provenance,
    Source,
    StepKind,
    canonical_json,
    content_hash,
    make_id,
)
from core.contracts.common import ScalarValue
from core.engine import AuditPipeline, InMemoryEvidenceStore
from core.engine.context import AuditContext
from core.verification.matching import Agreement, coerce, compare
from core.verification.pack import VerificationPack

#: Extractor name on excerpts an intervention supplied.
EXTRACTOR = "counterfactual"
EXTRACTOR_VERSION = "1.0.0"

_RANK = {kind: i for i, kind in enumerate(StepKind)}

#: The context slots each stage fills, to be taken from the trace when it is not re-run.
_SLOTS: dict[StepKind, tuple[str, ...]] = {
    StepKind.RESOLVE_REFERENCES: ("sources", "evidence", "unresolved_refs"),
    StepKind.OBSERVE: ("observations",),
    StepKind.VERIFY_CLAIMS: ("verifications",),
    StepKind.DETECT_OMISSIONS: ("omissions",),
    StepKind.DETECT_CONFLICTS: ("conflicts",),
    StepKind.EVALUATE_POLICY: ("policy_results",),
    StepKind.CHECK_COMPLETENESS: ("missing_info",),
    StepKind.PREDICT: (),
    StepKind.ASSESS_CONFIDENCE: ("confidence",),
    StepKind.DECIDE: ("verdict",),
}


class ReplayError(RuntimeError):
    """A counterfactual cannot be run (e.g. no policy pack to change the threshold of)."""


def _stored(trace: AuditTrace, slot: str) -> object:
    if slot == "confidence":
        return trace.verdict.confidence
    if slot == "verdict":
        return trace.verdict
    return getattr(trace, slot)


@dataclass(frozen=True)
class Change:
    """What a counterfactual replay changes. ``None`` keeps the stored input."""

    proposal: DecisionProposal | None = None
    evidence: tuple[Evidence, ...] | None = None
    rules: tuple[PolicyRule, ...] | None = None
    threshold: float | None = None
    #: The changed rules read exactly the fields the stored ones do, so the conflicts
    #: (which depend on the decisive fields) cannot change: start at policy.
    same_reads: bool = False

    def start(self) -> StepKind:
        if self.proposal is not None or self.evidence is not None:
            return StepKind.OBSERVE
        if self.rules is not None:
            return StepKind.EVALUATE_POLICY if self.same_reads else StepKind.DETECT_CONFLICTS
        if self.threshold is not None:
            return StepKind.ASSESS_CONFIDENCE
        return StepKind.DECIDE


class CounterfactualRunner:
    """Runs counterfactual replays of one stored audit with the pipeline that made it."""

    def __init__(self, trace: AuditTrace, pipeline: AuditPipeline) -> None:
        kind = trace.proposal.task.kind
        self.trace = trace
        self.stages = tuple(s for s in pipeline.stages if s.step_kind is not None)
        self.pack: VerificationPack | None = pipeline.pack_for(kind)
        self.policy = pipeline.policy_for(kind)
        self.reliability = pipeline.reliability
        self._store = InMemoryEvidenceStore(trace.sources, trace.evidence)

    @property
    def threshold(self) -> float:
        return self.trace.verdict.confidence.escalation_threshold

    def run(self, change: Change | None = None) -> AuditContext:
        """The audit's context after ``decide``, with ``change`` applied."""
        change = change or Change()
        t = self.trace
        start = change.start()
        proposal = change.proposal or t.proposal
        policy = self.policy
        if change.threshold is not None:
            if policy is None:
                raise ReplayError("no policy pack: the confidence threshold cannot be changed")
            policy = policy.model_copy(
                update={
                    "confidence": policy.confidence.model_copy(
                        update={"escalation_threshold": change.threshold}
                    )
                }
            )
        filled: dict[str, object] = {}
        for kind, slots in _SLOTS.items():
            if _RANK[kind] < _RANK[start]:
                filled.update({slot: _stored(t, slot) for slot in slots})
        if change.evidence is not None:
            filled["evidence"] = change.evidence
        ctx = AuditContext(
            proposal=proposal,
            proposal_hash=proposal.content_hash(),
            store=self._store,
            policy_rules=change.rules if change.rules is not None else t.policy_rules,
            component_versions=t.component_versions,
            run_id="run_counterfactual",
            started_at=t.run.started_at,
            clock=lambda: t.run.started_at,
            pack=self.pack,
            policy=policy,
            reliability=self.reliability,
            self_consistency=t.self_consistency,
            **filled,  # type: ignore[arg-type]
        )
        for stage in self.stages:
            assert stage.step_kind is not None
            if _RANK[stage.step_kind] < _RANK[start]:
                continue
            out = stage.run(ctx)
            ctx = replace(ctx, **out.updates)
        if ctx.verdict is None:  # pragma: no cover - the pipeline always has a decide stage
            raise ReplayError("the replay produced no verdict")
        return ctx


# ---------------------------------------------------------------------- excerpts


def _like(value: ScalarValue, old: object) -> ScalarValue:
    """``value`` in the JSON type of the value it replaces (an integral float for an int)."""
    if isinstance(old, bool) or isinstance(value, bool):
        return value
    if isinstance(old, int) and isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _format(value: ScalarValue, raw: str) -> str:
    """``value`` written the way ``raw`` (the text it replaces) was written."""
    if isinstance(value, bool):
        word = raw.strip().lower()
        if word in {"yes", "no"}:
            return "yes" if value else "no"
        return "true" if value else "false"
    if isinstance(value, int | float):
        digits = raw.strip()
        decimals = len(digits.rsplit(".", 1)[1]) if "." in digits else 0
        if decimals == 0 and not float(value).is_integer():
            return repr(value)
        number = f"{value:,.{decimals}f}" if "," in digits else f"{value:.{decimals}f}"
        return number
    return str(value)


def _agrees(pack: VerificationPack, field: str, raw: object, value: ScalarValue) -> bool:
    spec = pack.fields.get(field)
    if spec is None:
        return False
    got = coerce(raw, spec)  # type: ignore[arg-type]
    return got is not None and compare(got, value, spec).agreement is Agreement.AGREE


def rewrite(
    ev: Evidence,
    field: str,
    value: ScalarValue,
    pack: VerificationPack,
    source_type: str,
) -> Evidence | None:
    """``ev`` stating ``value`` for ``field`` instead; None if the field map can't do it."""
    smap = pack.source_map(source_type)
    if smap is None:
        return None
    span = ev.provenance.span
    if isinstance(span, JsonPointerSpan):
        rule = smap.json_.get(span.pointer)
        if rule is None or rule.field != field:
            return None
        new = _like(value, json.loads(ev.content))
        content = canonical_json(new)
        if not _agrees(pack, field, new, value):
            return None
        return ev.model_copy(update={"content": content, "content_hash": content_hash(content)})
    for rule in smap.text:
        if rule.field != field:
            continue
        m = rule.regex.search(ev.content)
        if m is None:
            continue
        start, end = m.span("value")
        content = ev.content[:start] + _format(value, m["value"]) + ev.content[end:]
        again = rule.regex.search(content)
        if again is None or not _agrees(pack, field, again["value"], value):
            return None
        return ev.model_copy(update={"content": content, "content_hash": content_hash(content)})
    return None


def supply(
    source: Source, field: str, value: ScalarValue, pack: VerificationPack
) -> Evidence | None:
    """A new excerpt of ``source`` stating ``value`` for ``field``, at the JSON pointer the
    field map reads it from. None if the field map reads the field only from text, or not
    from this source type at all (a counterfactual does not invent document layouts)."""
    smap = pack.source_map(source.source_type)
    if smap is None:
        return None
    pointers = sorted(p for p, r in smap.json_.items() if r.field == field)
    if not pointers or not _agrees(pack, field, value, value):
        return None
    pointer = pointers[0]
    content = canonical_json(value)
    return Evidence(
        id=make_id(IdPrefix.EVIDENCE, EXTRACTOR, source.id, pointer),
        content=content,
        content_hash=content_hash(content),
        provenance=Provenance(
            source_id=source.id,
            locator=f"{EXTRACTOR}:{pointer}",
            span=JsonPointerSpan(pointer=pointer),
            extraction_method=ExtractionMethod.STRUCTURED_FIELD,
            extractor=EXTRACTOR,
            extractor_version=EXTRACTOR_VERSION,
            extracted_at=source.received_at,
        ),
    )


@dataclass(frozen=True)
class EvidenceEdit:
    """What one intervention does to the case file: excerpts replaced and added."""

    replaced: Mapping[str, Evidence]
    added: tuple[Evidence, ...] = ()


def apply_edits(evidence: tuple[Evidence, ...], edits: list[EvidenceEdit]) -> tuple[Evidence, ...]:
    """The case file with every edit applied; an excerpt is added once, whoever adds it."""
    replaced: dict[str, Evidence] = {}
    added: list[Evidence] = []
    for e in edits:
        replaced.update(e.replaced)
        added += e.added
    out = [replaced.get(ev.id, ev) for ev in evidence]
    have = {ev.id for ev in out}
    for ev in added:
        if ev.id not in have:
            have.add(ev.id)
            out.append(ev)
    return tuple(out)
