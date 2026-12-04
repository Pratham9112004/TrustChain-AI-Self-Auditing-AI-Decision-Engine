"""The one interface every audit stage implements (ADR-013).

A stage reads the ``AuditContext`` and returns a ``StageOutput``: its new artifacts, the
graph nodes it consumed, and a one-line summary. It does **not** record its own audit
step. The pipeline builds the ``AuditStep`` from what the stage actually returned, so the
reasoning path in the trace is a byproduct of the computation, not a stage's account of it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Protocol

from core.contracts import StepKind
from core.engine.context import AuditContext


class StageContractError(RuntimeError):
    """A stage broke the stage contract (undeclared output, missing prerequisite...)."""


@dataclass(frozen=True)
class StageOutput:
    summary: str
    updates: Mapping[str, Any] = field(default_factory=dict)
    inputs: tuple[str, ...] = ()


class Stage(Protocol):
    #: Component name, e.g. ``stub_verifier``.
    name: ClassVar[str]
    #: Bumped whenever the stage's behaviour changes; part of the replay key.
    version: ClassVar[str]
    #: The audit step this stage records, or None for the final trace assembler.
    step_kind: ClassVar[StepKind | None]
    #: Context slots this stage fills; no two stages may fill the same slot.
    writes: ClassVar[frozenset[str]]

    def run(self, ctx: AuditContext) -> StageOutput: ...
