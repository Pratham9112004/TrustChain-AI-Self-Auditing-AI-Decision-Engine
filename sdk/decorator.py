"""``@audited``: put the auditor between an agent function and its caller.

    @audited(HttpAuditor("http://localhost:8000"))
    def underwrite(case_id: str) -> DecisionProposal: ...

    result = underwrite("APP-1")        # an AuditedDecision, not the raw proposal
    if result.requires_human: ...       # verdict ESCALATE_TO_HUMAN
    elif result.may_execute: ...        # ALLOW or ALLOW_WITH_WARNINGS (BLOCK: never run)

The caller never sees an unaudited proposal. The decorator also checks that the audit
it got back is about the proposal it sent (same ``proposal_hash``), so a transport bug
or a mixed-up response can't attach someone else's verdict to this decision.

Self-consistency (optional): with ``@audited(auditor, samples=N)`` the decorator calls
the agent function N more times with the same arguments and sends those re-runs along,
so the auditor can measure how stable the decision is. The decorator cannot set the
agent's temperature: the agent must sample (temperature > 0) for this to mean anything.
The first call is the proposal that gets audited and, if approved, executed.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import ParamSpec

from core.contracts import AuditedDecision, DecisionProposal
from sdk.transport import Auditor

P = ParamSpec("P")


class AuditMismatchError(RuntimeError):
    """The auditor returned an audit of a different proposal."""


def _proposal_of(agent_fn: Callable[..., object], value: object) -> DecisionProposal:
    if not isinstance(value, DecisionProposal):
        raise TypeError(
            f"{agent_fn.__qualname__} must return a DecisionProposal, got {type(value).__name__}"
        )
    return value


def audited(
    auditor: Auditor, *, samples: int = 0
) -> Callable[[Callable[P, DecisionProposal]], Callable[P, AuditedDecision]]:
    if samples < 0:
        raise ValueError("samples must be >= 0")

    def decorate(agent_fn: Callable[P, DecisionProposal]) -> Callable[P, AuditedDecision]:
        if inspect.iscoroutinefunction(agent_fn):
            raise TypeError("@audited supports synchronous agent functions only (for now)")

        @functools.wraps(agent_fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> AuditedDecision:
            proposal = _proposal_of(agent_fn, agent_fn(*args, **kwargs))
            reruns = tuple(
                _proposal_of(agent_fn, agent_fn(*args, **kwargs)) for _ in range(samples)
            )
            result = auditor.audit(proposal, reruns) if reruns else auditor.audit(proposal)
            if not isinstance(result, AuditedDecision):
                raise TypeError(f"auditor returned {type(result).__name__}, not AuditedDecision")
            if result.trace.proposal_hash != proposal.content_hash():
                raise AuditMismatchError(
                    f"audit {result.trace_id} is for a different proposal than {proposal.id}"
                )
            return result

        return wrapper

    return decorate
