"""LexicalBaseline: a deliberately simple free-text checker, for the eval only (ADR-024).

Not an LLM and not used by default. It exists so the eval can report *some* number for
free-text claims without an API key, and so a future LLM run has a floor to beat. It
compares content words (crudely stemmed to their first five letters) between the claim
and each line of the cited excerpts:

- at least half of the claim's content words appear in one line -> SUPPORTED,
  or CONTRADICTED if that line carries a negation the claim does not;
- otherwise it abstains (UNSUPPORTED ``citation_silent``).

It cannot see paraphrase, synonyms or antonyms ("part-time" vs "full-time" looks like
support). Its results are recorded as deterministic, method ``lexical_baseline``.
"""

from __future__ import annotations

import re

from core.contracts import (
    Claim,
    Evidence,
    EvidenceQuote,
    UnsupportedReason,
    VerificationLayer,
    VerificationStatus,
)
from core.verification.freetext import FreeTextResult
from core.verification.pack import FieldSpec

_WORD = re.compile(r"[^\W_]+")
_STOP = frozenset(
    {
        *("the", "and", "for", "with", "from", "that", "this", "into", "onto", "over"),
        *("under", "about", "are", "was", "were", "has", "have", "had", "been", "its"),
        *("our", "their", "his", "her", "they", "them", "you", "your", "per", "via", "not"),
    }
)
_NEGATIONS = frozenset({"not", "no", "never", "without", "none", "nor", "denied", "rejected"})


def _stems(text: str) -> set[str]:
    words = [w.casefold() for w in _WORD.findall(text)]
    return {w[:5] for w in words if len(w) >= 3 and w not in _STOP}


def _negated(text: str) -> bool:
    words = {w.casefold() for w in _WORD.findall(text)}
    return bool(words & _NEGATIONS) or "n't" in text.casefold()


class LexicalBaseline:
    layer = VerificationLayer.DETERMINISTIC
    method = "lexical_baseline"
    method_version = "1.0.0"
    component_tag = None

    def check(
        self, claim: Claim, spec: FieldSpec, excerpts: tuple[Evidence, ...]
    ) -> FreeTextResult:
        target = _stems(str(claim.value))
        best: tuple[float, Evidence, int, int] | None = None
        for ev in excerpts:
            offset = 0
            for line in ev.content.splitlines(keepends=True):
                body = line.strip()
                if body and target:
                    score = len(target & _stems(body)) / len(target)
                    start = offset + line.index(body)
                    if best is None or score > best[0]:
                        best = (score, ev, start, start + len(body))
                offset += len(line)
        if best is None or best[0] < 0.5:
            return FreeTextResult(
                VerificationStatus.UNSUPPORTED,
                UnsupportedReason.CITATION_SILENT,
                (),
                "Lexical baseline: no cited line shares enough words with the claim.",
            )
        score, ev, start, end = best
        quote = EvidenceQuote(evidence_id=ev.id, start=start, end=end, quote=ev.content[start:end])
        negated = _negated(quote.quote) and not _negated(str(claim.value))
        status = VerificationStatus.CONTRADICTED if negated else VerificationStatus.SUPPORTED
        return FreeTextResult(
            status,
            None,
            (quote,),
            f"Lexical baseline: {score:.0%} word overlap with {ev.id}"
            + (", which is negated." if negated else "."),
        )
