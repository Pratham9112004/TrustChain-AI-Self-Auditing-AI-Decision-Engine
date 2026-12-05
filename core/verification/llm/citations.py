"""Validate the spans an LLM cites (principle 9).

The model returns ``{evidence_id, quote}`` pairs; it is never trusted with offsets. The
validator checks that the evidence ID is one of the excerpts it was *given* (not merely
one that exists somewhere) and that the quote occurs verbatim in that excerpt; it then
computes the offsets itself (first occurrence). Any failure rejects the whole answer.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from core.contracts import Evidence, EvidenceQuote


class CitationError(ValueError):
    """A citation that does not exist where the model says it does."""


def validate_citations(raw: Any, excerpts: Mapping[str, Evidence]) -> tuple[EvidenceQuote, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, str):
        raise CitationError("citations must be a list")
    quotes: list[EvidenceQuote] = []
    for i, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise CitationError(f"citation {i} is not an object")
        eid, quote = item.get("evidence_id"), item.get("quote")
        if not isinstance(eid, str) or not isinstance(quote, str) or not quote:
            raise CitationError(f"citation {i} needs a string evidence_id and a non-empty quote")
        ev = excerpts.get(eid)
        if ev is None:
            raise CitationError(f"citation {i} names {eid!r}, which it was not given")
        start = ev.content.find(quote)
        if start < 0:
            raise CitationError(f"citation {i}: {quote!r} does not occur verbatim in {eid}")
        quotes.append(
            EvidenceQuote(evidence_id=eid, start=start, end=start + len(quote), quote=quote)
        )
    return tuple(dict.fromkeys(quotes))
