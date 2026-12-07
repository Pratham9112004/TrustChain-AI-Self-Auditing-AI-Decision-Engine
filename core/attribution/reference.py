"""What an attribution can see: the reference mode (ADR-043).

The attribution algorithm is the same in both modes; the reference decides what it is
given.

- ``ProductionReference``: what a deployment has. The facts are the ones the outcome
  revealed (often partial), regret is the regret that actually happened, and the agent
  can be re-run only if the deployer registered a replay hook (``AgentReplayer``).
- A **simulator reference** (built by a simulator driver, never by the core) also
  knows every true fact, each case's true probability that a decision is right (so
  policy backtests use *expected* regret, free of outcome noise), and a reference agent
  that decides the case the way a correct agent would.

The core never imports a simulator: it only sees this protocol.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from core.contracts import AuditTrace, Decision, DecisionProposal, Evidence, Outcome, ReferenceMode
from core.contracts.common import ScalarValue


@runtime_checkable
class AgentReplayer(Protocol):
    """A hook that re-runs the agent on (counterfactual) evidence.

    ``rerun`` must return a proposal for the same task, citing the given evidence. On
    the audit's own evidence it must reproduce the decision the agent made, or the
    attribution falls back to reading the trace.
    """

    def rerun(self, trace: AuditTrace, evidence: tuple[Evidence, ...]) -> DecisionProposal: ...


@runtime_checkable
class AttributionReference(Protocol):
    mode: ReferenceMode

    @property
    def replayer(self) -> AgentReplayer | None: ...

    def facts(self, trace: AuditTrace, outcome: Outcome) -> Mapping[str, ScalarValue]:
        """The true field values the attribution may use for this case."""
        ...

    def p_correct(self, trace: AuditTrace, decision: Decision) -> float | None:
        """P(``decision`` is right for this case), if known (simulator only)."""
        ...

    def reference_proposal(
        self, trace: AuditTrace, evidence: tuple[Evidence, ...]
    ) -> DecisionProposal | None:
        """What a correct agent proposes on this evidence, if a reference agent exists."""
        ...


@dataclass(frozen=True)
class ProductionReference:
    """Revealed facts only, realized regret, an optional agent replay hook."""

    hook: AgentReplayer | None = None
    mode: ReferenceMode = ReferenceMode.PRODUCTION

    @property
    def replayer(self) -> AgentReplayer | None:
        return self.hook

    def facts(self, trace: AuditTrace, outcome: Outcome) -> Mapping[str, ScalarValue]:
        return dict(outcome.revealed_facts)

    def p_correct(self, trace: AuditTrace, decision: Decision) -> float | None:
        return None

    def reference_proposal(
        self, trace: AuditTrace, evidence: tuple[Evidence, ...]
    ) -> DecisionProposal | None:
        return None
