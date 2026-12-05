"""The seam for Layer 2: judging a claim against free text (ADR-021/022).

Code can tell whether 412.50 equals 412.5, but not whether "Quarterly team offsite,
Hamburg" backs "Team offsite in Hamburg". That judgement goes through this interface. Its
main implementation is the LLM entailment verifier (``core.verification.llm``); the
eval also plugs in a lexical baseline, for comparison only.

The verifier only ever sees the excerpts the claim cites, runs *after* the deterministic
checks, and cannot override them: it is asked only about claims those checks left open.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from core.contracts import (
    Claim,
    Evidence,
    EvidenceQuote,
    UnsupportedReason,
    VerificationLayer,
    VerificationStatus,
)
from core.verification.pack import FieldSpec


@dataclass(frozen=True)
class FreeTextResult:
    status: VerificationStatus
    reason: UnsupportedReason | None
    citations: tuple[EvidenceQuote, ...]
    explanation: str


class FreeTextVerifier(Protocol):
    #: Layer the results are recorded under (LLM for an LLM; deterministic for heuristics).
    layer: VerificationLayer
    #: Method slug recorded on the verification, e.g. 'llm_entailment'.
    method: str
    #: Version recorded on the verification; changes whenever answers could change.
    method_version: str
    #: For ``ComponentVersions.llm``: 'provider:model@prompt', or None if not an LLM.
    component_tag: str | None

    def check(
        self, claim: Claim, spec: FieldSpec, excerpts: tuple[Evidence, ...]
    ) -> FreeTextResult:
        """Judge ``claim`` against ``excerpts`` (all cited by it). Citations must quote them."""
        ...
