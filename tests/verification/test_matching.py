"""Layer 1 matchers: parsing, coercion, comparison with tolerances, candidates in text."""

from __future__ import annotations

import pytest

from core.verification.matching import (
    Agreement,
    bare_scalar,
    coerce,
    compare,
    date_candidates,
    find_phrase,
    infer_spec,
    normalize_entity,
    number_candidates,
    parse_boolean,
    parse_date,
    parse_number,
    same_unit,
)
from core.verification.pack import FieldSpec, FieldType, Tolerance

A = Agreement
NUM = FieldSpec(type=FieldType.NUMBER)


# ---------------------------------------------------------------------- parsing


@pytest.mark.parametrize(
    "raw, out",
    [
        (412.5, 412.5),
        (7, 7),
        ("412.50", 412.5),
        (" 6,250.00 ", 6250.0),
        ("1,000", 1000),
        ("-3", -3),
        ("1.234,50", None),  # another locale's format: never guessed
        ("12,34", None),
        ("abc", None),
        (True, None),  # a bool is not a number
        (None, None),
        (float("nan"), None),
        (float("inf"), None),
    ],
)
def test_parse_number(raw, out):
    assert parse_number(raw) == out


@pytest.mark.parametrize(
    "raw, out",
    [
        ("2026-03-12", "2026-03-12"),
        ("2026-03-12T10:00:00Z", "2026-03-12"),
        ("12 Mar 2026", "2026-03-12"),
        ("12 March 2026", "2026-03-12"),
        ("Mar 12, 2026", "2026-03-12"),
        ("Sept. 1, 2026", "2026-09-01"),
        ("03/04/2026", None),  # ambiguous without a format
        ("2026-02-30", None),  # not a calendar day
        ("soon", None),
        (20260312, None),
    ],
)
def test_parse_date(raw, out):
    d = parse_date(raw)
    assert (d.isoformat() if d else None) == out


def test_parse_date_with_a_declared_format():
    assert parse_date("03/04/2026", "%d/%m/%Y").isoformat() == "2026-04-03"
    assert parse_date("2026-04-03", "%d/%m/%Y").isoformat() == "2026-04-03"  # falls back


def test_parse_boolean_uses_the_pack_vocabulary():
    spec = FieldSpec(type=FieldType.BOOLEAN, true_values=("approved",), false_values=("denied",))
    assert parse_boolean("Approved", spec) is True
    assert parse_boolean("denied", spec) is False
    assert parse_boolean("yes", spec) is True
    assert parse_boolean(False, spec) is False
    assert parse_boolean("pending", spec) is None
    assert parse_boolean(1, spec) is None
    clash = FieldSpec(type=FieldType.BOOLEAN, true_values=("no",))
    assert parse_boolean("no", clash) is None  # in both vocabularies: refuse to pick


def test_normalize_entity():
    assert normalize_entity("Northwind Traders, Inc.") == "northwind traders"
    assert normalize_entity("Smith & Sons Ltd") == "smith and sons"
    assert normalize_entity("  ACME   GmbH ") == "acme"


@pytest.mark.parametrize(
    "value, kind",
    [
        (True, FieldType.BOOLEAN),
        (3, FieldType.NUMBER),
        (2.5, FieldType.NUMBER),
        ("2026-01-01", FieldType.DATE),
        ("E-1042", FieldType.TEXT),
        (None, FieldType.TEXT),
    ],
)
def test_infer_spec(value, kind):
    assert infer_spec(value).type is kind


def test_coerce_by_type():
    assert coerce("12 Mar 2026", FieldSpec(type=FieldType.DATE)) == "2026-03-12"
    assert coerce("  lodging ", FieldSpec(type=FieldType.STRING)) == "lodging"
    assert coerce("   ", FieldSpec(type=FieldType.STRING)) is None
    assert coerce(True, FieldSpec(type=FieldType.STRING)) is None
    assert coerce(None, FieldSpec(type=FieldType.ENTITY)) is None
    assert coerce(42, FieldSpec(type=FieldType.TEXT)) == "42"


# ---------------------------------------------------------------------- comparison


def test_numbers_within_and_beyond_tolerance():
    spec = FieldSpec(type=FieldType.NUMBER, tolerance=Tolerance(abs=0.01, rel=0.001))
    # allowed gap = 0.01 + 0.001 * 1000 = 1.01
    assert compare(1001.0, 1000.0, spec).agreement is A.AGREE
    assert compare(1001.02, 1000.0, spec).agreement is A.CONTRADICT
    assert compare(0.1 + 0.2, 0.3, NUM).agreement is A.AGREE  # float noise is not a gap


def test_units_must_match():
    spec = FieldSpec(type=FieldType.NUMBER, unit="EUR")
    assert compare(10, 10, spec, claimed_unit="USD").agreement is A.CONTRADICT
    assert compare(10, 10, spec, claimed_unit="eur").agreement is A.AGREE
    assert compare(10, 10, NUM, claimed_unit="USD").agreement is A.AGREE  # one side unknown
    assert same_unit(None, "EUR") is None


def test_dates_with_day_tolerance():
    spec = FieldSpec(type=FieldType.DATE, tolerance=Tolerance(days=1))
    assert compare("2026-03-12", "13 Mar 2026", spec).agreement is A.AGREE
    assert compare("2026-03-12", "2026-03-14", spec).agreement is A.CONTRADICT


def test_entities_compare_through_aliases():
    spec = FieldSpec(type=FieldType.ENTITY, aliases={"Northwind Traders": ("Northwind",)})
    assert compare("Northwind Traders Inc.", "NORTHWIND", spec).agreement is A.AGREE
    assert compare("Contoso", "Northwind", spec).agreement is A.CONTRADICT
    plain = FieldSpec(type=FieldType.ENTITY)
    assert compare("Contoso Ltd", "contoso", plain).agreement is A.AGREE


def test_booleans_and_strings():
    b = FieldSpec(type=FieldType.BOOLEAN, true_values=("approved",))
    assert compare(True, "approved", b).agreement is A.AGREE
    assert compare(False, "approved", b).agreement is A.CONTRADICT
    s = FieldSpec(type=FieldType.STRING)
    assert compare("Lodging", "lodging", s).agreement is A.AGREE
    assert compare("travel", "lodging", s).agreement is A.CONTRADICT


def test_text_and_unreadable_values_are_undecided():
    assert compare("a", "a", FieldSpec(type=FieldType.TEXT)).agreement is A.UNDECIDED
    assert compare("x", 1, NUM).agreement is A.UNDECIDED
    cmp = compare(1, "x", NUM)
    assert cmp.agreement is A.UNDECIDED and "observed value" in cmp.explanation


# ---------------------------------------------------------------------- candidates


def test_number_candidates_skip_dates_and_take_units():
    text = "Date: 2026-11-28  Total: 412.50 EUR  fee USD 3  rate 5%"
    found = [(text[c.start : c.end], c.value, c.unit) for c in number_candidates(text)]
    assert found == [("412.50", 412.5, "EUR"), ("3", 3, "USD"), ("5", 5, "%")]


def test_number_candidates_ignore_other_number_formats_and_words():
    assert number_candidates("Total: 1.234,50 EUR") == []
    assert number_candidates("version 1.2.3, room 4B") == []


def test_date_candidates():
    text = "Booked 2026-03-01, stayed 12 Mar 2026 and Mar 14, 2026; paid 03/04/2026."
    assert [c.value for c in date_candidates(text)] == ["2026-03-01", "2026-03-12", "2026-03-14"]
    with_format = date_candidates(text, "%d/%m/%Y")
    assert with_format[-1].value == "2026-04-03"


def test_find_phrase_matches_whole_words_ignoring_case_and_spacing():
    assert find_phrase("Employer:  NORTHWIND   Traders", "northwind traders") == (11, 30)
    assert find_phrase("Northwinds", "Northwind") is None
    assert find_phrase("anything", "  ") is None


def test_bare_scalar_strips_json_string_quotes_only():
    assert bare_scalar('"approved"') == "approved"
    assert bare_scalar("412.5") == "412.5"
    assert bare_scalar('"') == '"'


def test_impossible_dates_in_text_are_not_candidates():
    assert date_candidates("due 31 Feb 2026 or 2026-02-30") == []
    assert date_candidates("paid 13/13/2026", "%d/%m/%Y") == []
