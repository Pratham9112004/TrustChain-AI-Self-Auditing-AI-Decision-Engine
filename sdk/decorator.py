"""``@audited``: put the auditor between an agent function and its caller.

    @audited(HttpAuditor("http://localhost:8000"))
    def underwrite(case_id: str) -> DecisionProposal: ...

    result = underwrite("APP-1")        # an AuditedDecision, not the raw proposal
    if result.requires_human: ...

The caller never sees an unaudited proposal. The decorator also checks that the audit
it got back is about the proposal it sent (same ``proposal_hash``), so a transport bug
or a mixed-up response can't attach someone else's verdict to this decision.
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


def audited(
    auditor: Auditor,
) -> Callable[[Callable[P, DecisionProposal]], Callable[P, AuditedDecision]]:
    def decorate(agent_fn: Callable[P, DecisionProposal]) -> Callable[P, AuditedDecision]:
        if inspect.iscoroutinefunction(agent_fn):
            raise TypeError("@audited supports synchronous agent functions only (for now)")

        @functools.wraps(agent_fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> AuditedDecision:
            proposal = agent_fn(*args, **kwargs)
            if not isinstance(proposal, DecisionProposal):
                raise TypeError(
                    f"{agent_fn.__qualname__} must return a DecisionProposal, "
                    f"got {type(proposal).__name__}"
                )
            result = auditor.audit(proposal)
            if not isinstance(result, AuditedDecision):
                raise TypeError(f"auditor returned {type(result).__name__}, not AuditedDecision")
            if result.trace.proposal_hash != proposal.content_hash():
                raise AuditMismatchError(
                    f"audit {result.trace_id} is for a different proposal than {proposal.id}"
                )
            return result

        return wrapper

    return decorate
