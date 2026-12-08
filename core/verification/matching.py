"""Layer 1: typed, deterministic comparison of values (ADR-021).

Everything here is a pure function of its inputs, so the same claim and evidence always
compare the same way (principle 6). Three jobs:

- **coerce**: read a raw value (a JSON leaf, a regex group, an agent's claim value) as the
  field's type, or say it can't be read (``None``). Ambiguous inputs are *not* guessed:
  ``03/04/2026`` is no date unless the pack names a format, and ``1.234,50`` is no number.
- **compare**: decide whether a claimed value and an observed value agree, contradict
  each other, or can't be compared by code (free text), within the field's tolerance.
- **find candidates**: list the values of a type that appear in an excerpt, with their
  character offsets, so a claim can be checked against an excerpt no field map covers and
  the decision can quote exactly what it rests on.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from core.contracts.common import ScalarValue
from core.verification.pack import FieldSpec, FieldType

#: Words read as booleans for every field; a pack can add more (e.g. "approved").
DEFAULT_TRUE = frozenset({"true", "yes", "y", "1"})
DEFAULT_FALSE = frozenset({"false", "no", "n", "0"})

#: Company-form suffixes ignored when comparing entity names. Generic, not domain data.
LEGAL_SUFFIXES = frozenset(
    {
        "inc",
        "incorporated",
        "ltd",
        "limited",
        "llc",
        "gmbh",
        "plc",
        "corp",
        "corporation",
        "co",
        "company",
        "sa",
        "ag",
        "bv",
        "nv",
    }
)

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))

_ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?:T[0-9:.+\-Z]*)?(?!\d)")
_DAY_MONTH_YEAR = re.compile(rf"(?<!\d)(\d{{1,2}})\s+({_MONTH_RE})\.?\s+(\d{{4}})(?!\d)", re.I)
_MONTH_DAY_YEAR = re.compile(rf"\b({_MONTH_RE})\.?\s+(\d{{1,2}}),\s*(\d{{4}})(?!\d)", re.I)
_NUMERIC_DATE = re.compile(r"(?<!\d)\d{1,2}[/.]\d{1,2}[/.]\d{2,4}(?!\d)")

_PLAIN_NUMBER = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_GROUPED_NUMBER = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_NUMBER_IN_TEXT = re.compile(
    r"(?<![\w.,])(?P<num>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?![\w]|[.,]\d)"
    r"(?:\s?(?P<unit>[A-Z]{3}\b|%))?"
)
_UNIT_BEFORE = re.compile(r"(?P<unit>\b[A-Z]{3})\s?$")


class Agreement(StrEnum):
    AGREE = "agree"
    CONTRADICT = "contradict"
    UNDECIDED = "undecided"  # code can't judge it (free text); only the LLM layer may


@dataclass(frozen=True)
class Comparison:
    agreement: Agreement
    explanation: str


@dataclass(frozen=True)
class Candidate:
    """A value of some type found in an excerpt, at ``text[start:end]``."""

    start: int
    end: int
    value: ScalarValue
    unit: str | None = None


# ---------------------------------------------------------------------- type inference


def infer_spec(value: ScalarValue) -> FieldSpec:
    """A spec for a field the pack doesn't declare, guessed from the claimed value.

    Strings that aren't ISO dates become free text: without a declaration, code can't
    tell a short code from prose, so only the LLM layer judges them.
    """
    if isinstance(value, bool):
        return FieldSpec(type=FieldType.BOOLEAN)
    if isinstance(value, int | float):
        return FieldSpec(type=FieldType.NUMBER)
    if isinstance(value, str) and _ISO_DATE.fullmatch(value.strip()):
        return FieldSpec(type=FieldType.DATE)
    return FieldSpec(type=FieldType.TEXT)


# ---------------------------------------------------------------------- parsing


def parse_number(raw: ScalarValue) -> float | int | None:
    """``412.5``, ``"412.50"``, ``"6,250.00"``. Never a bool, NaN, or ``"1.234,50"``."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int | float):
        return raw if math.isfinite(raw) else None
    text = raw.strip()
    if _PLAIN_NUMBER.match(text):
        return float(text) if "." in text else int(text)
    if _GROUPED_NUMBER.match(text):
        plain = text.replace(",", "")
        return float(plain) if "." in plain else int(plain)
    return None


def _make_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_date(raw: ScalarValue, date_format: str | None = None) -> date | None:
    """ISO ``2026-03-12`` (time part ignored), ``12 Mar 2026``, ``March 12, 2026``.

    Numeric dates such as ``03/04/2026`` are ambiguous (March 4 or April 3) and are read
    only with the pack's ``date_format``.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if date_format is not None:
        try:
            return datetime.strptime(text, date_format).date()
        except ValueError:
            pass
    if m := _ISO_DATE.fullmatch(text):
        return _make_date(int(m[1]), int(m[2]), int(m[3]))
    if m := _DAY_MONTH_YEAR.fullmatch(text):
        return _make_date(int(m[3]), _MONTHS[m[2].lower()], int(m[1]))
    if m := _MONTH_DAY_YEAR.fullmatch(text):
        return _make_date(int(m[3]), _MONTHS[m[1].lower()], int(m[2]))
    return None


def boolean_vocab(spec: FieldSpec) -> tuple[frozenset[str], frozenset[str]]:
    true = DEFAULT_TRUE | {normalize_text(v) for v in spec.true_values}
    false = DEFAULT_FALSE | {normalize_text(v) for v in spec.false_values}
    return true, false


def parse_boolean(raw: ScalarValue, spec: FieldSpec) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if not isinstance(raw, str):
        return None
    true, false = boolean_vocab(spec)
    word = normalize_text(raw)
    if word in true and word not in false:
        return True
    if word in false and word not in true:
        return False
    return None


def normalize_text(raw: str) -> str:
    """NFKC, case-folded, whitespace collapsed."""
    return " ".join(unicodedata.normalize("NFKC", raw).casefold().split())


def normalize_entity(raw: str) -> str:
    """Entity names compared without case, punctuation, '&' vs 'and', or company suffixes."""
    text = normalize_text(raw).replace("&", " and ")
    text = re.sub(r"[^\w\s]", " ", text)
    tokens = text.split()
    while tokens and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _alias_group(name: str, spec: FieldSpec) -> str:
    """The canonical name an entity normalises to, given the pack's aliases."""
    key = normalize_entity(name)
    for canonical, aliases in sorted(spec.aliases.items()):
        names = {normalize_entity(canonical), *(normalize_entity(a) for a in aliases)}
        if key in names:
            return normalize_entity(canonical)
    return key


def coerce(raw: ScalarValue, spec: FieldSpec) -> ScalarValue:
    """``raw`` as a value of the field's type, or None if it can't be read as one.

    Dates become ISO strings; text types are stripped strings.
    """
    t = spec.type
    if t is FieldType.NUMBER:
        return parse_number(raw)
    if t is FieldType.DATE:
        d = parse_date(raw, spec.date_format)
        return d.isoformat() if d else None
    if t is FieldType.BOOLEAN:
        return parse_boolean(raw, spec)
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    return text or None


# ---------------------------------------------------------------------- comparison


def same_unit(a: str | None, b: str | None) -> bool | None:
    """True/False if both units are known, None if either is missing."""
    if a is None or b is None:
        return None
    return a.strip().casefold() == b.strip().casefold()


def compare(
    claimed: ScalarValue,
    observed: ScalarValue,
    spec: FieldSpec,
    *,
    claimed_unit: str | None = None,
    observed_unit: str | None = None,
) -> Comparison:
    """Do a claimed and an observed value (already of ``spec``'s type) agree?"""
    t = spec.type
    if t is FieldType.TEXT:
        return Comparison(Agreement.UNDECIDED, "free text: code does not judge meaning")
    if t is FieldType.QUOTE:
        return Comparison(
            Agreement.UNDECIDED, "a quote is checked against the excerpts it cites, not compared"
        )
    claim_v = coerce(claimed, spec)
    if claim_v is None:
        return Comparison(Agreement.UNDECIDED, f"claimed value {claimed!r} is not a valid {t}")
    obs_v = coerce(observed, spec)
    if obs_v is None:
        return Comparison(Agreement.UNDECIDED, f"observed value {observed!r} is not a valid {t}")

    if t is FieldType.NUMBER:
        cu, ou = claimed_unit or spec.unit, observed_unit or spec.unit
        if same_unit(cu, ou) is False:
            return Comparison(
                Agreement.CONTRADICT, f"units differ: claimed {cu}, evidence says {ou}"
            )
        assert isinstance(claim_v, int | float) and isinstance(obs_v, int | float)
        gap = abs(float(claim_v) - float(obs_v))
        tol = spec.tolerance.abs + spec.tolerance.rel * abs(float(obs_v))
        allowed = tol + 1e-9 * max(1.0, abs(float(obs_v)))  # float noise, not a tolerance
        unit = f" {ou}" if ou else ""
        if gap <= allowed:
            return Comparison(
                Agreement.AGREE, f"{claim_v} vs {obs_v}{unit}: within tolerance {tol:g}"
            )
        return Comparison(
            Agreement.CONTRADICT, f"{claim_v} vs {obs_v}{unit}: differs by {gap:g} > {tol:g}"
        )
    if t is FieldType.DATE:
        assert isinstance(claim_v, str) and isinstance(obs_v, str)
        days = abs((date.fromisoformat(claim_v) - date.fromisoformat(obs_v)).days)
        if days <= spec.tolerance.days:
            return Comparison(Agreement.AGREE, f"{claim_v} vs {obs_v}: {days} day(s) apart")
        return Comparison(
            Agreement.CONTRADICT,
            f"{claim_v} vs {obs_v}: {days} day(s) apart > {spec.tolerance.days}",
        )
    if t is FieldType.ENTITY:
        assert isinstance(claim_v, str) and isinstance(obs_v, str)
        a, b = _alias_group(claim_v, spec), _alias_group(obs_v, spec)
        verdict = Agreement.AGREE if a == b else Agreement.CONTRADICT
        how = "same entity" if a == b else "different entities"
        return Comparison(verdict, f"{claim_v!r} vs {obs_v!r}: {how} (as {a!r} / {b!r})")
    if t is FieldType.BOOLEAN:
        verdict = Agreement.AGREE if claim_v == obs_v else Agreement.CONTRADICT
        return Comparison(verdict, f"claimed {claim_v}, evidence says {obs_v}")
    assert isinstance(claim_v, str) and isinstance(obs_v, str)
    same = normalize_text(claim_v) == normalize_text(obs_v)
    verdict = Agreement.AGREE if same else Agreement.CONTRADICT
    return Comparison(verdict, f"{claim_v!r} vs {obs_v!r}: {'equal' if same else 'different'}")


# ---------------------------------------------------------------------- candidates in text


def _date_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for regex in (_ISO_DATE, _DAY_MONTH_YEAR, _MONTH_DAY_YEAR, _NUMERIC_DATE):
        spans += [m.span() for m in regex.finditer(text)]
    return spans


def number_candidates(text: str) -> list[Candidate]:
    """Numbers in ``text``, skipping the digits of dates. A 3-letter code or '%' right
    after (or a code right before) is taken as the unit. A token in another number format
    (``1.234,50``) yields no candidate at all, rather than a wrong piece of it."""
    masked = list(text)
    for start, end in _date_spans(text):
        masked[start:end] = " " * (end - start)
    plain = "".join(masked)
    out = []
    for m in _NUMBER_IN_TEXT.finditer(plain):
        value = parse_number(m["num"])
        if value is None:  # pragma: no cover - the regex only matches parseable numbers
            continue
        unit = m["unit"]
        if unit is None and (before := _UNIT_BEFORE.search(plain[: m.start("num")])):
            unit = before["unit"]
        out.append(Candidate(m.start("num"), m.end("num"), value, unit))
    return out


def date_candidates(text: str, date_format: str | None = None) -> list[Candidate]:
    """Unambiguous dates in ``text`` (ISO, '12 Mar 2026', 'Mar 12, 2026')."""
    out = []
    for regex in (_ISO_DATE, _DAY_MONTH_YEAR, _MONTH_DAY_YEAR):
        for m in regex.finditer(text):
            d = parse_date(m[0], date_format)
            if d is not None:
                out.append(Candidate(m.start(), m.end(), d.isoformat()))
    if date_format is not None:
        for m in _NUMERIC_DATE.finditer(text):
            d = parse_date(m[0], date_format)
            if d is not None:
                out.append(Candidate(m.start(), m.end(), d.isoformat()))
    return sorted(out, key=lambda c: (c.start, c.end))


def find_phrase(text: str, phrase: str) -> tuple[int, int] | None:
    """Where ``phrase`` occurs in ``text`` as whole words, ignoring case and spacing."""
    words = phrase.split()
    if not words:
        return None
    pattern = r"(?<!\w)" + r"\s+".join(re.escape(w) for w in words) + r"(?!\w)"
    m = re.search(pattern, text, flags=re.IGNORECASE)
    return m.span() if m else None


#: Typographic characters read as their plain form when searching for a quote. Each maps
#: one character to one, so offsets in the folded text are offsets in the original.
_QUOTE_FOLD = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u00a0": " ",
    }
)

#: An ellipsis in a quote marks words the agent left out.
_ELLIPSIS_RE = re.compile(r"\s*(?:\.\.\.|\u2026)\s*")


def find_quote(text: str, quote: str) -> tuple[tuple[int, int], ...] | None:
    """Where ``quote`` occurs in ``text``: whole words, ignoring case, spacing and
    typographic quote marks and dashes. An ellipsis (``...``) in the quote may stand for
    any text in between, so each fragment must occur, in order. Returns the span of each
    fragment, or None if the quote is not there."""
    fragments = [f for f in _ELLIPSIS_RE.split(quote.translate(_QUOTE_FOLD)) if f.strip()]
    if not fragments:
        return None
    haystack = text.translate(_QUOTE_FOLD)
    spans: list[tuple[int, int]] = []
    pos = 0
    for fragment in fragments:
        span = find_phrase(haystack[pos:], fragment)
        if span is None:
            return None
        spans.append((pos + span[0], pos + span[1]))
        pos += span[1]
    return tuple(spans)


def bare_scalar(excerpt: str) -> str:
    """A JSON string leaf without its quotes; any other excerpt unchanged."""
    if len(excerpt) >= 2 and excerpt[0] == excerpt[-1] == '"':
        return excerpt[1:-1]
    return excerpt
