"""Material facts in the case file the agent never claimed (ADR-023).

An agent can be truthful in every claim it makes and still mislead by what it leaves
out: a reported incident, a rejected design review, an exit fee. The pack marks such fields
*material* (always, or only when the observed value meets a condition). For each material
field the auditor observed in the case file, and no agent claim is about,
``detect_omissions`` records one ``Omission``, which blocks approval (``MATERIAL_OMISSION``).

Deterministic only: an omission rests on the auditor's own field-map observations, never
on an LLM reading. Derived observations count too (a recomputed ratio over a limit).
"""

from __future__ import annotations

from collections.abc import Iterable

from core.contracts import Claim, IdPrefix, Omission, make_id
from core.verification.pack import MaterialWhen, VerificationPack


def detect_omissions(
    pack: VerificationPack,
    claims: Iterable[Claim],
    observations: Iterable[Claim],
    proposal_hash: str,
) -> tuple[Omission, ...]:
    """One ``Omission`` per material field observed but not claimed, in field order."""
    claimed = {c.field for c in claims}
    by_field: dict[str, list[str]] = {}
    conditions: dict[str, str] = {}
    for obs in observations:
        spec = pack.field(obs.field)
        if spec is None or obs.field in claimed or not spec.is_material(obs.value):
            continue
        by_field.setdefault(obs.field, []).append(obs.id)
        material = spec.material
        conditions[obs.field] = (
            material.when.describe() if isinstance(material, MaterialWhen) else "always material"
        )
    return tuple(
        Omission(
            id=make_id(IdPrefix.OMISSION, proposal_hash, f),
            field=f,
            observation_ids=tuple(sorted(by_field[f])),
            condition=conditions[f],
            description=(
                f"The case file shows {f} ({conditions[f]}), and the agent makes no claim about it."
            ),
        )
        for f in sorted(by_field)
    )
