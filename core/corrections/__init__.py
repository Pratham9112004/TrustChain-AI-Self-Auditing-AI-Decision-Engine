"""Corrections for blocked and escalated decisions (ADR-056).

``compute_corrections(trace)`` gives one correction per blocker and warning, computed by
code from the trace; ``correction_problems`` checks a stored set against its trace; and
``reword_corrections`` lets an LLM rephrase them, keeping only rewordings that answer a
real correction. The package never imports the engine.
"""

from __future__ import annotations

from core.corrections.compute import Describe, compute_corrections, correction_problems
from core.corrections.reword import Reworded, reword_corrections

__all__ = [
    "Describe",
    "Reworded",
    "compute_corrections",
    "correction_problems",
    "reword_corrections",
]
