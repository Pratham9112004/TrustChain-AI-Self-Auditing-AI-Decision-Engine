"""Re-reading an excerpt from its raw source (ADR-015).

An excerpt is only trustworthy if anyone can go back to the raw source, apply the span,
and get the same text. This module is that check, kept in one place so adapters, stores
and lineage queries all agree on what a span means:

- ``CharSpan`` on ``text/plain``: the excerpt is ``raw[start:end]``.
- ``JsonPointerSpan`` on ``application/json``: the excerpt is ``canonical_json`` of the
  value the RFC 6901 pointer selects.
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any

from core.contracts import CharSpan, JsonPointerSpan, canonical_json
from core.contracts.evidence import Span


class MediaType(StrEnum):
    TEXT = "text/plain"
    JSON = "application/json"


class SpanError(ValueError):
    """A span that does not fit its raw source."""


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def parse_json(text: str) -> Any:
    """Strict JSON: NaN and Infinity are rejected (canonical JSON could not represent them)."""
    return json.loads(text, parse_constant=_reject_constant)


def unescape_token(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def escape_token(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def resolve_pointer(document: Any, pointer: str) -> Any:
    """The value at ``pointer`` (RFC 6901). Raises SpanError if it does not exist."""
    if pointer == "":
        return document
    if not pointer.startswith("/"):
        raise SpanError(f"JSON pointer must be empty or start with '/': {pointer!r}")
    value = document
    for raw_token in pointer[1:].split("/"):
        token = unescape_token(raw_token)
        if isinstance(value, dict):
            if token not in value:
                raise SpanError(f"JSON pointer {pointer!r}: no key {token!r}")
            value = value[token]
        elif isinstance(value, list):
            if not token.isdigit() or (token != "0" and token.startswith("0")):
                raise SpanError(f"JSON pointer {pointer!r}: {token!r} is not an array index")
            index = int(token)
            if index >= len(value):
                raise SpanError(f"JSON pointer {pointer!r}: index {index} out of range")
            value = value[index]
        else:
            raise SpanError(f"JSON pointer {pointer!r}: cannot descend into a scalar")
    return value


def resolve_span(raw: str, media_type: MediaType | str, span: Span) -> str:
    """The excerpt ``span`` selects in ``raw``. Raises SpanError if it does not fit."""
    media_type = MediaType(media_type)
    if isinstance(span, CharSpan):
        if media_type is not MediaType.TEXT:
            raise SpanError(f"a char span needs a {MediaType.TEXT} source, not {media_type}")
        if span.end > len(raw):
            raise SpanError(f"char span {span.start}-{span.end} is past the end ({len(raw)})")
        return raw[span.start : span.end]
    if isinstance(span, JsonPointerSpan):
        if media_type is not MediaType.JSON:
            raise SpanError(f"a JSON pointer span needs a {MediaType.JSON} source")
        try:
            document = parse_json(raw)
        except ValueError as exc:
            raise SpanError(f"raw source is not valid JSON: {exc}") from exc
        return canonical_json(resolve_pointer(document, span.pointer))
    raise SpanError(f"unknown span type {type(span).__name__}")  # pragma: no cover


def describe_span(span: Span | None) -> str:
    """Short human-readable form, e.g. 'chars 12-30' or 'json /body/total'."""
    if span is None:
        return "no span"
    if isinstance(span, CharSpan):
        return f"chars {span.start}-{span.end}"
    return f"json {span.pointer or '(root)'}"
