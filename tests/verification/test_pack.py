"""Verification packs: strict loading, validation, versioning, derivations, the registry."""

from __future__ import annotations

from copy import deepcopy

import pytest

from core.verification.pack import (
    Condition,
    Derivation,
    FieldSpec,
    FieldType,
    MaterialWhen,
    PackError,
    PackRegistry,
    SourceMap,
    TextRule,
    VerificationPack,
    condition_holds,
)
from tests.verification.builders import EXPENSE, PACK_DIR, PACKS

SHIPPED = ["code_review", "expense", "loan", "refund", "support_qa"]

MINIMAL = {
    "pack": "mini",
    "task_kinds": ["mini_task"],
    "fields": {
        "a.x": {"type": "number"},
        "a.y": {"type": "number"},
        "a.z": {"type": "number"},
        "a.name": {"type": "entity"},
    },
    "sources": {
        "rec": {
            "json": {"/x": "a.x"},
            "text": [{"field": "a.name", "pattern": "^N: (?P<value>.+)$"}],
        }
    },
    "derivations": {"z_v1": {"op": "sum", "inputs": ["a.x", "a.y"], "output": "a.z"}},
}


def mini(**changes) -> dict:
    data = deepcopy(MINIMAL)
    data.update(changes)
    return data


def test_the_shipped_packs_load():
    assert [p.pack for p in PACKS.packs] == SHIPPED
    assert PACKS.for_task("expense_reimbursement") is EXPENSE
    assert PACKS.for_task("loan_underwriting").pack == "loan"


def test_short_form_json_rules_expand():
    p = VerificationPack.from_mapping(MINIMAL)
    rule = p.source_map("rec").json_["/x"]
    assert rule.field == "a.x" and rule.unit_pointer is None
    assert p.source_map("nope") is None
    assert p.field("a.x").type is FieldType.NUMBER and p.field("a.q") is None


def test_source_types_for_a_field_come_from_the_field_map():
    loan = PACKS.for_task("loan_underwriting")
    assert loan.source_types_for("applicant.monthly_debt") == (
        "api.credit_bureau",
        "db.loan_applications",
    )
    assert loan.source_types_for("applicant.monthly_income") == ("paystub",)  # a text rule
    assert loan.source_types_for("applicant.dti") == ()  # derived, read from nowhere


def test_version_is_a_content_hash():
    a = VerificationPack.from_mapping(MINIMAL)
    b = VerificationPack.from_mapping(mini(description="changed"))
    assert a.version.startswith("mini@") and len(a.version) == len("mini@") + 12
    assert a.version == VerificationPack.from_mapping(deepcopy(MINIMAL)).version
    assert a.version != b.version


@pytest.mark.parametrize(
    "bad, message",
    [
        ({"fields": {"a.x": {"type": "number", "colour": "red"}}}, "Extra inputs"),
        ({"fields": {"a.x": {"type": "bignum"}}}, "type"),
        (
            {"derivations": {"z_v1": {"op": "power", "inputs": ["a.x", "a.y"], "output": "a.z"}}},
            "op",
        ),
        ({"sources": {"rec": {"json": {"/x": "a.undeclared"}}}}, "is not declared"),
        (
            {"sources": {"rec": {"text": [{"field": "a.undeclared", "pattern": "(?P<value>x)"}]}}},
            "is not declared",
        ),
        (
            {"sources": {"rec": {"text": [{"field": "a.name", "pattern": "no group"}]}}},
            "named group 'value'",
        ),
        (
            {"sources": {"rec": {"text": [{"field": "a.name", "pattern": "(?P<value>"}]}}},
            "does not compile",
        ),
        (
            {"derivations": {"z_v1": {"op": "sum", "inputs": ["a.x", "a.name"], "output": "a.z"}}},
            "not a number",
        ),
        (
            {"derivations": {"z_v1": {"op": "sum", "inputs": ["a.x", "a.q"], "output": "a.z"}}},
            "is not declared",
        ),
        (
            {
                "derivations": {
                    "z_v1": {"op": "sum", "inputs": ["a.x", "a.y"], "output": "a.z"},
                    "z_v2": {"op": "product", "inputs": ["a.x", "a.y"], "output": "a.z"},
                }
            },
            "already derived",
        ),
        ({"task_kinds": ["t", "t"]}, "twice"),
        ({"task_kinds": []}, "task_kinds"),
    ],
)
def test_malformed_packs_are_rejected(bad, message):
    with pytest.raises(PackError, match=message):
        VerificationPack.from_mapping(mini(**bad))


@pytest.mark.parametrize(
    "spec, message",
    [
        ({"type": "string", "tolerance": {"abs": 1}}, "only applies to numbers"),
        ({"type": "number", "tolerance": {"days": 1}}, "only applies to dates"),
        ({"type": "string", "aliases": {"A": ["B"]}}, "only apply to entities"),
        ({"type": "string", "true_values": ["y"]}, "only apply to booleans"),
        ({"type": "string", "date_format": "%d"}, "only applies to dates"),
        ({"type": "date", "unit": "EUR"}, "only applies to numbers"),
        (
            {"type": "boolean", "material": {"when": {"op": "gt", "value": 1}}},
            "only apply to numbers",
        ),
    ],
)
def test_options_must_fit_the_field_type(spec, message):
    with pytest.raises(ValueError, match=message):
        FieldSpec.model_validate(spec)


def test_not_a_mapping():
    with pytest.raises(PackError, match="must be a mapping"):
        VerificationPack.from_mapping(["pack"])


def test_yaml_is_strict(tmp_path):
    path = tmp_path / "dup.yaml"
    path.write_text("pack: a\npack: b\ntask_kinds: [t]\n", encoding="utf-8")
    with pytest.raises(PackError, match="duplicate key 'pack'"):
        VerificationPack.from_yaml(path)
    path.write_text("pack: [unclosed\n", encoding="utf-8")
    with pytest.raises(PackError, match="not valid YAML"):
        VerificationPack.from_yaml(path)


@pytest.mark.parametrize(
    "op, inputs, values, out",
    [
        ("product", ["a", "b"], {"a": 2, "b": 3.5}, 7.0),
        ("sum", ["a", "b", "c"], {"a": 1, "b": 2, "c": 3}, 6.0),
        ("difference", ["a", "b"], {"a": 5, "b": 7}, -2.0),
        ("quotient", ["a", "b"], {"a": 1, "b": 3}, 0.3333),
        ("quotient", ["a", "b"], {"a": 1, "b": 0}, None),  # undefined, not an error
    ],
)
def test_derivation_ops(op, inputs, values, out):
    d = Derivation(op=op, inputs=tuple(f"x.{i}" for i in inputs), output="x.out", round=4)
    assert d.compute({f"x.{k}": v for k, v in values.items()}) == out


def test_derivation_without_rounding_keeps_full_precision():
    d = Derivation(op="quotient", inputs=("x.a", "x.b"), output="x.c")
    assert d.compute({"x.a": 1, "x.b": 3}) == 1 / 3


@pytest.mark.parametrize(
    "kw, message",
    [
        ({"op": "quotient", "inputs": ("x.a", "x.b", "x.c")}, "exactly 2"),
        ({"op": "sum", "inputs": ("x.a", "x.a")}, "listed twice"),
        ({"op": "sum", "inputs": ("x.a", "x.out")}, "cannot be one of the inputs"),
        ({"op": "sum", "inputs": ("x.a",)}, "at least 2"),
    ],
)
def test_derivation_shape(kw, message):
    with pytest.raises(ValueError, match=message):
        Derivation(output="x.out", **kw)


def test_derivations_are_ordered_by_dependency_and_cycles_are_rejected():
    chained = mini(
        fields={f"a.{k}": {"type": "number"} for k in "xyzw"},
        sources={},
        derivations={
            "a_w": {"op": "sum", "inputs": ["a.z", "a.x"], "output": "a.w"},
            "b_z": {"op": "sum", "inputs": ["a.x", "a.y"], "output": "a.z"},
        },
    )
    p = VerificationPack.from_mapping(chained)
    assert [n for n, _ in p.derivations_in_order()] == ["b_z", "a_w"]
    cyclic = deepcopy(chained)
    cyclic["derivations"]["b_z"]["inputs"] = ["a.w", "a.y"]
    with pytest.raises(PackError, match="cycle"):
        PackRegistry([VerificationPack.from_mapping(cyclic)])


def test_registry_rejects_two_packs_for_one_task_kind():
    a = VerificationPack.from_mapping(MINIMAL)
    b = VerificationPack.from_mapping(mini(pack="other"))
    with pytest.raises(PackError, match="claimed by mini and other"):
        PackRegistry([a, b])


def test_registry_from_dir_reads_every_yaml():
    assert [p.pack for p in PackRegistry.from_dir(PACK_DIR).packs] == SHIPPED


@pytest.mark.parametrize(
    "op, threshold, value, holds",
    [
        ("eq", False, False, True),
        ("eq", False, 0, True),  # Python equality; packs compare like types
        ("ne", "x", "y", True),
        ("gt", 0, 1, True),
        ("ge", 1, 1, True),
        ("lt", 5, 5, False),
        ("le", 5, 5, True),
        ("gt", 0, True, False),  # a bool is never an ordered number
        ("gt", 0, "7", False),
    ],
)
def test_condition_holds(op, threshold, value, holds):
    assert condition_holds(Condition(op=op, value=threshold), value) is holds


def test_materiality():
    assert FieldSpec(type=FieldType.NUMBER, material="always").is_material(0)
    when = FieldSpec(type=FieldType.NUMBER, material=MaterialWhen(when=Condition(op="gt", value=0)))
    assert when.is_material(2) and not when.is_material(0)
    assert not FieldSpec(type=FieldType.NUMBER).is_material(1)
    assert Condition(op="ge", value=3).describe() == "value >= 3"


def test_text_rule_regex_is_cached():
    rule = TextRule(field="a.b", pattern=r"^T: (?P<value>\d+)$")
    assert rule.regex is rule.regex
    assert SourceMap.model_validate({"json": {}}).json_ == {}


def test_a_json_map_must_be_a_mapping():
    with pytest.raises(ValueError):
        SourceMap.model_validate({"json": ["/x"]})
