"""Policy packs: loading, validation, versions, and the registry by task kind."""

from __future__ import annotations

from typing import Any

import pytest

from core.contracts import ForbiddenRule, HumanApprovalRule, RuleKind
from core.policy.pack import DEFAULT_MIN_MARGIN, PolicyPack, PolicyPackError, PolicyRegistry
from core.verification.pack import PackRegistry
from tests.policy.builders import POLICY_PACKS, VERIFICATION_PACKS

RULE = {
    "id": "rule_t.max",
    "kind": "threshold",
    "version": "1.0.0",
    "description": "d",
    "field": "x.amount",
    "operator": "le",
    "operand": 10,
    "severity": "hard",
    "on_fail": "deny",
}
SHIPPED = ["code_review", "expense", "loan", "refund", "support_qa"]
PACK = {"pack": "t", "task_kinds": ["demo"], "rules": [RULE]}


def load(**patch: Any) -> PolicyPack:
    return PolicyPack.from_mapping({**PACK, **patch})


# ---------------------------------------------------------------------- the shipped packs


@pytest.fixture(scope="module")
def registry() -> PolicyRegistry:
    return PolicyRegistry.from_dir(POLICY_PACKS)


def test_shipped_packs_load_for_their_task_kinds(registry):
    assert [p.pack for p in registry.packs] == SHIPPED
    assert registry.for_task("expense_reimbursement").pack == "expense"
    assert registry.for_task("loan_underwriting").pack == "loan"
    assert registry.for_task("unknown") is None


def test_shipped_packs_use_every_rule_kind(registry):
    kinds = {RuleKind(r.kind) for p in registry.packs for r in p.rules}
    assert kinds == set(RuleKind)


def test_shipped_rules_read_only_fields_their_domain_declares(registry):
    verification = PackRegistry.from_dir(VERIFICATION_PACKS)
    for pack in registry.packs:
        domain = verification.for_task(pack.task_kinds[0])
        assert pack.unknown_fields(set(domain.fields)) == []


def test_shipped_human_approval_and_forbidden_rules(registry):
    loan = registry.for_task("loan_underwriting")
    review = loan.rule("rule_loan.large_loan_review")
    assert isinstance(review, HumanApprovalRule)
    assert (review.above, review.unit) == (50000, "USD")
    no_deny = loan.rule("rule_loan.no_auto_deny")
    assert isinstance(no_deny, ForbiddenRule) and no_deny.decisions == ("deny",)
    assert loan.rule("rule_loan.ghost") is None


# ---------------------------------------------------------------------- validation


def test_a_minimal_pack():
    pack = load()
    assert pack.conflicts.min_margin == DEFAULT_MIN_MARGIN
    assert pack.version.startswith("t@") and len(pack.version) == len("t@") + 12


def test_version_changes_with_any_rule_or_setting():
    base = load().version
    assert load(rules=[{**RULE, "operand": 11}]).version != base
    assert load(conflicts={"min_margin": 0.6}).version != base
    assert load().version == base


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"rules": [RULE, RULE]}, "rule rule_t.max is listed twice"),
        ({"rules": [{**RULE, "id": "rule_other.max"}]}, "must be namespaced as rule_t.<name>"),
        ({"rules": [{**RULE, "kind": "lambda"}]}, "does not match any of the expected tags"),
        ({"rules": [{**RULE, "operand": "ten"}]}, "needs a numeric operand"),
        ({"task_kinds": []}, "at least 1"),
        ({"task_kinds": ["demo", "demo"]}, "task_kinds lists a kind twice"),
        ({"conflicts": {"min_margin": 1.5}}, "less than or equal to 1"),
        ({"conflicts": {"margin": 0.5}}, "Extra inputs"),
        ({"priority": 1}, "Extra inputs"),
    ],
)
def test_malformed_packs_are_rejected(patch, match):
    with pytest.raises(PolicyPackError, match=match):
        load(**patch)


def test_a_pack_must_be_a_mapping():
    with pytest.raises(PolicyPackError, match="must be a mapping"):
        PolicyPack.from_mapping(["not", "a", "pack"])


def test_yaml_is_strict(tmp_path):
    path = tmp_path / "dup.yaml"
    path.write_text("pack: t\npack: u\ntask_kinds: [demo]\n", encoding="utf-8")
    with pytest.raises(PolicyPackError, match="duplicate key 'pack'"):
        PolicyPack.from_yaml(path)


def test_unknown_fields_are_reported():
    assert load().unknown_fields({"x.other"}) == [
        "rule_t.max reads x.amount, which the verification pack does not declare"
    ]


def test_two_packs_cannot_claim_one_task_kind():
    with pytest.raises(PolicyPackError, match="claimed by t and u"):
        PolicyRegistry([load(), load(pack="u", rules=[])])


def test_registry_lists_each_pack_once(tmp_path):
    (tmp_path / "t.yaml").write_text("pack: t\ntask_kinds: [a, b]\nrules: []\n", encoding="utf-8")
    registry = PolicyRegistry.from_dir(tmp_path)
    assert [p.pack for p in registry.packs] == ["t"]
    assert registry.for_task("a") is registry.for_task("b")


# ---------------------------------------------------------------------- confidence settings


def test_confidence_settings_default_to_the_core_defaults():
    settings = load().confidence
    assert settings.escalation_threshold == 0.5
    assert settings.weight_map() == {
        "claim_support": 1.0,
        "source_reliability": 0.5,
        "agreement": 1.0,
        "conflict": 1.0,
        "completeness": 1.0,
        "policy_flags": 0.5,
    }


def test_a_pack_overrides_the_threshold_and_named_weights_only():
    settings = load(
        confidence={"escalation_threshold": 0.7, "weights": {"conflict": 2, "agreement": 0}}
    ).confidence
    assert settings.escalation_threshold == 0.7
    weights = settings.weight_map()
    assert (weights["conflict"], weights["agreement"], weights["claim_support"]) == (2, 0, 1)


@pytest.mark.parametrize(
    ("confidence", "match"),
    [
        ({"weights": {"vibes": 1}}, "weights"),
        ({"weights": {"conflict": -1}}, "finite and >= 0"),
        ({"weights": {"conflict": float("inf")}}, "finite and >= 0"),
        ({"weights": {"conflict": float("nan")}}, "finite and >= 0"),
        ({"escalation_threshold": 1.5}, "escalation_threshold"),
        ({"threshold": 0.5}, "threshold"),
    ],
)
def test_bad_confidence_settings_are_rejected_when_the_pack_loads(confidence, match):
    with pytest.raises(PolicyPackError, match=match):
        load(confidence=confidence)


def test_confidence_settings_are_part_of_the_pack_version():
    assert load().version != load(confidence={"escalation_threshold": 0.6}).version
    assert load().version == load(confidence={"escalation_threshold": 0.5}).version


def test_shipped_packs_state_their_threshold():
    packs = PolicyRegistry.from_dir(POLICY_PACKS).packs
    assert sorted(p.pack for p in packs) == SHIPPED
    for pack in packs:
        assert "confidence" in pack.model_fields_set  # stated, not defaulted
        assert pack.confidence.escalation_threshold == 0.5
