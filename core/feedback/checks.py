"""Which source statements did the outcome confirm or refute? (ADR-037)

An outcome may reveal ground-truth field values (``Outcome.revealed_facts``). For each
one, every auditor **observation** of that field that was read directly from evidence
is compared with the revealed value, using the same comparison as claim verification
(the domain's verification pack: types, units, tolerances, aliases). Each source behind
the observation gets one check: correct or not.

Not checked:

- derived observations (a ratio computed from two readings): an error there belongs to
  its inputs, which are checked themselves;
- agent claims: the agent is not a source; its accuracy is a separate question;
- comparisons code cannot decide (free text, unparseable values): no update beats a
  guessed one.
"""

from __future__ import annotations

from collections.abc import Mapping

from core.contracts import AuditTrace, SourceCheck
from core.contracts.common import ScalarValue
from core.verification.matching import Agreement, compare, infer_spec
from core.verification.pack import VerificationPack


def check_sources(
    trace: AuditTrace,
    revealed: Mapping[str, ScalarValue],
    pack: VerificationPack | None = None,
) -> tuple[SourceCheck, ...]:
    """One check per (source, field) the revealed facts cover, ordered by source and field."""
    evidence = {e.id: e for e in trace.evidence}
    sources = {s.id: s for s in trace.sources}
    seen: set[tuple[str, str]] = set()
    checks: list[SourceCheck] = []
    for obs in sorted(trace.observations, key=lambda o: o.id):
        if obs.field not in revealed or not obs.evidence_ids:
            continue
        actual = revealed[obs.field]
        if actual is None:
            continue
        spec = (pack.field(obs.field) if pack is not None else None) or infer_spec(actual)
        result = compare(obs.value, actual, spec, claimed_unit=obs.unit)
        if result.agreement is Agreement.UNDECIDED:
            continue
        source_ids = sorted(
            {evidence[e].provenance.source_id for e in obs.evidence_ids if e in evidence}
        )
        for sid in source_ids:
            if (sid, obs.field) in seen or sid not in sources:
                continue
            seen.add((sid, obs.field))
            checks.append(
                SourceCheck(
                    observation_id=obs.id,
                    source_id=sid,
                    source_type=sources[sid].source_type,
                    field=obs.field,
                    stated=obs.value,
                    actual=actual,
                    correct=result.agreement is Agreement.AGREE,
                    explanation=result.explanation,
                )
            )
    return tuple(sorted(checks, key=lambda c: (c.source_type, c.source_id, c.field)))
