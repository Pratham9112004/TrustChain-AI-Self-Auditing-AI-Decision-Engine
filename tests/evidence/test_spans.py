"""Span resolution: char slices, RFC 6901 pointers, strict JSON (core/evidence/spans.py)."""

from __future__ import annotations

import pytest

from core.contracts import CharSpan, JsonPointerSpan
from core.evidence import (
    MediaType,
    SpanError,
    describe_span,
    escape_token,
    parse_json,
    resolve_pointer,
    resolve_span,
)

DOC = {"a": {"b/c": [10, {"~k": None}], "": "empty key"}, "list": [], "x": "y"}


@pytest.mark.parametrize(
    ("pointer", "expected"),
    [
        ("", DOC),
        ("/a/b~1c/0", 10),
        ("/a/b~1c/1/~0k", None),
        ("/a/", "empty key"),
        ("/list", []),
        ("/x", "y"),
    ],
)
def test_resolve_pointer(pointer, expected):
    assert resolve_pointer(DOC, pointer) == expected


@pytest.mark.parametrize(
    ("pointer", "match"),
    [
        ("x", "must be empty or start with '/'"),
        ("/missing", "no key 'missing'"),
        ("/a/b~1c/2", "index 2 out of range"),
        ("/a/b~1c/01", "not an array index"),
        ("/a/b~1c/-", "not an array index"),
        ("/x/deeper", "cannot descend into a scalar"),
    ],
)
def test_resolve_pointer_errors(pointer, match):
    with pytest.raises(SpanError, match=match):
        resolve_pointer(DOC, pointer)


def test_escape_round_trips_with_pointer_resolution():
    doc = {"a/b~c": 1}
    assert resolve_pointer(doc, "/" + escape_token("a/b~c")) == 1
    assert escape_token("a/b~c") == "a~1b~0c"


def test_char_span_reads_the_slice():
    assert resolve_span("hello world", MediaType.TEXT, CharSpan(start=6, end=11)) == "world"
    assert resolve_span("héllo", "text/plain", CharSpan(start=1, end=2)) == "é"


def test_json_span_reads_the_canonical_value():
    raw = '{"b": {"y": 1, "x": [true, null]},  "s": "hé"}'
    assert resolve_span(raw, MediaType.JSON, JsonPointerSpan(pointer="/b")) == (
        '{"x":[true,null],"y":1}'
    )
    assert resolve_span(raw, MediaType.JSON, JsonPointerSpan(pointer="/s")) == '"hé"'


@pytest.mark.parametrize(
    ("raw", "media_type", "span", "match"),
    [
        ("abc", MediaType.TEXT, CharSpan(start=1, end=4), "past the end"),
        ("{}", MediaType.JSON, CharSpan(start=0, end=1), "needs a text/plain source"),
        ("abc", MediaType.TEXT, JsonPointerSpan(pointer=""), "needs a application/json source"),
        ("{nope", MediaType.JSON, JsonPointerSpan(pointer=""), "not valid JSON"),
        ('{"a": 1}', MediaType.JSON, JsonPointerSpan(pointer="/b"), "no key 'b'"),
    ],
)
def test_resolve_span_errors(raw, media_type, span, match):
    with pytest.raises(SpanError, match=match):
        resolve_span(raw, media_type, span)


def test_unknown_media_type_is_rejected():
    with pytest.raises(ValueError, match="text/html"):
        resolve_span("x", "text/html", CharSpan(start=0, end=1))


@pytest.mark.parametrize("text", ["NaN", '{"a": Infinity}', "-Infinity"])
def test_parse_json_rejects_non_finite_numbers(text):
    with pytest.raises(ValueError, match="not valid JSON"):
        parse_json(text)


def test_describe_span():
    assert describe_span(None) == "no span"
    assert describe_span(CharSpan(start=1, end=5)) == "chars 1-5"
    assert describe_span(JsonPointerSpan(pointer="/a")) == "json /a"
    assert describe_span(JsonPointerSpan(pointer="")) == "json (root)"
