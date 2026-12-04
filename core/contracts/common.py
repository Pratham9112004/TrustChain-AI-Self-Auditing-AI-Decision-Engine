"""Base model and shared field types for every contract (ADR-005)."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

SCHEMA_VERSION = "1.0"


class Contract(BaseModel):
    """Base for every contract: immutable and strict about unknown fields.

    - ``frozen``: an audit record is never mutated after it is built.
    - ``extra="forbid"``: a misspelled field is an error, not silently dropped data.
    - Sequences are tuples, so they are immutable too. (Free-form JSON fields such as
      ``DecisionProposal.context`` are dicts; they are covered by the proposal hash.)
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class Decision(StrEnum):
    """The three possible outputs. Abstaining is a first-class decision (principle 4)."""

    APPROVE = "approve"
    DENY = "deny"
    ESCALATE_TO_HUMAN = "escalate_to_human"


#: A probability or score in [0, 1].
Probability = Annotated[float, Field(ge=0.0, le=1.0)]

#: JSON scalar value a claim can carry. Domain meaning comes from the field path.
ScalarValue = bool | int | float | str | None

#: Dotted, lowercase field path in the domain vocabulary, e.g. ``applicant.annual_income``.
FieldPath = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$", max_length=128)
]

#: Short lowercase identifier for categories, components and methods
#: (``bank_statement``, ``weighted_mean_v1``, ``llm:example-model``).
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.:-]{0,63}$")]

#: ``sha256:<64 hex>``.
ContentHash = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]

#: Free-form version label (semver, git sha, model id...). Non-empty, no whitespace.
Version = Annotated[str, StringConstraints(pattern=r"^\S{1,64}$")]

#: Business identifier of the case being decided (an application number, a ticket...).
CaseId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]

NonEmptyText = Annotated[str, StringConstraints(min_length=1, max_length=4000)]
