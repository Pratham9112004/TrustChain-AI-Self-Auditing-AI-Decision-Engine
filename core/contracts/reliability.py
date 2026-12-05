"""Source reliability as a Beta distribution, one per source type (ADR-016).

Reliability is "how often does a source of this type state the truth?". It is modelled
as Beta(alpha, beta): think of alpha as pseudo-counts of correct statements and beta as
pseudo-counts of wrong ones. The registry starts from hand-set **priors**. Until outcomes
update them (feedback phase), ``mean`` is an assumption written down by a person, not a
calibrated probability (principle 7), and it must never be presented as one.
"""

from __future__ import annotations

from pydantic import Field

from core.contracts.common import Contract, NonEmptyText, Slug


class BetaPrior(Contract):
    alpha: float = Field(gt=0, description="Pseudo-count of correct statements.")
    beta: float = Field(gt=0, description="Pseudo-count of wrong statements.")

    @property
    def mean(self) -> float:
        """Expected reliability under this distribution."""
        return self.alpha / (self.alpha + self.beta)

    @property
    def strength(self) -> float:
        """alpha + beta: how many observations the prior is 'worth'."""
        return self.alpha + self.beta

    def __str__(self) -> str:
        return f"Beta({self.alpha:g}, {self.beta:g})"


class SourceTypePrior(Contract):
    source_type: Slug
    prior: BetaPrior
    note: NonEmptyText | None = Field(
        default=None, description="Why this prior was chosen (it is an assumption)."
    )
