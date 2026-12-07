"""Outcome adapters: how a domain reports what actually happened (ADR-037).

The core knows nothing about what an outcome *means*. An adapter (in ``plugins/``)
reads a domain payload into an ``Outcome`` and judges whether the proposed decision
turned out right. It returns None when the decision cannot be judged (an escalation
hands the case to a person, so "was escalating correct?" is not an outcome of the case).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol, runtime_checkable

from core.contracts import AuditTrace, Decision, IdPrefix, Outcome, OutcomeReport, make_id


class OutcomeAdapterError(ValueError):
    """A payload the adapter cannot read, or an unknown adapter."""


@runtime_checkable
class OutcomeAdapter(Protocol):
    name: str
    version: str

    def outcome(self, report: OutcomeReport, trace: AuditTrace) -> Outcome:
        """The outcome the report describes. Raises ``OutcomeAdapterError`` on a bad payload."""
        ...

    def judge(self, trace: AuditTrace, outcome: Outcome) -> bool | None:
        """Was the proposed decision right? None if this adapter cannot judge it."""
        ...

    def judge_decision(self, decision: Decision, outcome: Outcome) -> bool | None:
        """Would ``decision`` have been right, given this outcome? (For counterfactual
        proposals, e.g. a reference agent's, ADR-041.) None if it cannot be judged."""
        ...


def outcome_id(trace_id: str, adapter: str) -> str:
    """One outcome per trace and adapter: a second report about the same audit is a duplicate."""
    return make_id(IdPrefix.OUTCOME, trace_id, adapter)


class OutcomeAdapters:
    """Adapters by name."""

    def __init__(self, adapters: Iterable[OutcomeAdapter] = ()) -> None:
        self._by_name: dict[str, OutcomeAdapter] = {}
        for a in adapters:
            if a.name in self._by_name:
                raise ValueError(f"outcome adapter {a.name!r} registered twice")
            self._by_name[a.name] = a

    def get(self, name: str) -> OutcomeAdapter:
        try:
            return self._by_name[name]
        except KeyError:
            known = ", ".join(sorted(self._by_name)) or "none"
            raise OutcomeAdapterError(
                f"unknown outcome adapter {name!r} (known: {known})"
            ) from None

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._by_name))
