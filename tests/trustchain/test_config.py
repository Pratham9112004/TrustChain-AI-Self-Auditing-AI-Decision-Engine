"""The project's policy file over the built-in decision pack: every edit validated."""

from __future__ import annotations

import pytest

from core.contracts import RuleEffect
from trustchain.config import (
    GITIGNORE,
    STARTER_POLICY,
    ConfigError,
    LLMSettings,
    Packs,
    ProjectPaths,
    ProjectPolicy,
    load_policy,
)
from trustchain.service import provider_from_policy


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_the_built_in_pack_covers_every_decision_kind():
    packs = Packs(ProjectPolicy())
    for kind in ("architecture_decision", "technical_decision", "project_decision",
                 "risky_action"):  # fmt: skip
        assert packs.policies.for_task(kind) is not None
        assert packs.verification.for_task(kind) is not None
    assert packs.priors.prior("project.requirements").prior.alpha == 9


def test_ensure_writes_state_dir_gitignore_and_a_starter_policy(tmp_path):
    paths = ProjectPaths(tmp_path)
    paths.ensure()
    assert paths.shared.is_dir() and paths.private.is_dir()
    assert paths.policy.read_text(encoding="utf-8") == STARTER_POLICY
    assert "audits/private/" in paths.gitignore.read_text(encoding="utf-8")
    paths.gitignore.write_text("# emptied\n", encoding="utf-8")
    paths.policy.write_text("requirements: [X.md]\n", encoding="utf-8")
    paths.ensure()  # the .gitignore is restored, the policy kept
    assert paths.gitignore.read_text(encoding="utf-8") == GITIGNORE
    assert load_policy(paths.policy).requirements == ("X.md",)


def test_a_missing_or_commented_out_policy_is_the_default(tmp_path):
    assert load_policy(tmp_path / "none.yaml") == ProjectPolicy()
    assert load_policy(write(tmp_path / "p.yaml", STARTER_POLICY)) == ProjectPolicy()


def test_rules_can_be_disabled_overridden_and_added(tmp_path):
    policy = load_policy(write(tmp_path / "p.yaml", """
packs:
  architecture:
    disable: [rule_architecture.risks_named]
    override:
      rule_architecture.high_impact_needs_a_person: {on_fail: flag, severity: soft}
    add:
      - id: rule_architecture.no_rejections
        kind: forbidden
        version: 1.0.0
        description: An agent may not reject on its own.
        decisions: [deny]
        severity: hard
        on_fail: escalate
    confidence: {escalation_threshold: 0.7}
"""))  # fmt: skip
    base = Packs(ProjectPolicy()).policies.for_task("architecture_decision")
    pack = Packs(policy).policies.for_task("architecture_decision")
    ids = [r.id for r in pack.rules]
    assert "rule_architecture.risks_named" not in ids
    assert ids[-1] == "rule_architecture.no_rejections"
    assert pack.rule("rule_architecture.high_impact_needs_a_person").on_fail is RuleEffect.FLAG
    assert pack.confidence.escalation_threshold == 0.7
    assert pack.version != base.version  # every audit names the rules it ran with
    # other packs are untouched
    assert Packs(policy).policies.for_task("technical_decision") == Packs(
        ProjectPolicy()
    ).policies.for_task("technical_decision")


@pytest.mark.parametrize(
    "text, message",
    [
        ("packs: {nosuch: {}}", "no built-in pack named nosuch"),
        ("packs: {architecture: {disable: [rule_architecture.nope]}}", "no rule"),
        ("packs: {architecture: {override: {rule_architecture.nope: {}}}}", "no rule"),
        (
            "packs: {architecture: {override: {rule_architecture.risks_named: {kind: forbidden}}}}",
            "can't be changed",
        ),
        (
            "packs: {architecture: {override: {rule_architecture.risks_named: {on_fail: maybe}}}}",
            "the edited pack is invalid",
        ),
        (
            "packs: {architecture: {add: [{id: rule_architecture.x, kind: threshold, version: '1',"
            " description: d, field: no.such, operator: eq, operand: 1, severity: hard,"
            " on_fail: escalate}]}}",
            "does not declare",
        ),
        ("unknown_key: 1", "invalid policy"),
        ("- a list", "must be a mapping"),
        ("a: 1\na: 2\n", "duplicate key"),
        ("requirements: [", "not valid YAML"),
    ],
)
def test_a_bad_policy_file_is_an_error_never_ignored(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        Packs(load_policy(write(tmp_path / "p.yaml", text)))


def test_the_llm_is_off_unless_configured_and_keyed(monkeypatch):
    assert provider_from_policy(LLMSettings()) == (None, None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    llm, why = provider_from_policy(LLMSettings(provider="anthropic"))
    assert llm is None and "ANTHROPIC_API_KEY is not set" in why


def test_hook_settings_merge_over_the_default_decision_files(tmp_path):
    from trustchain.config import DEFAULT_DECISION_FILES

    assert ProjectPolicy().hooks.decision_files == DEFAULT_DECISION_FILES
    assert ProjectPolicy().hooks.detect_undeclared
    policy = load_policy(
        write(
            tmp_path / "p.yaml",
            """
hooks:
  detect_undeclared: false
  decision_files:
    ci: [ci/*.yml]
""",
        )
    )
    assert not policy.hooks.detect_undeclared
    assert policy.hooks.decision_files["ci"] == ("ci/*.yml",)
    assert policy.hooks.decision_files["dependencies"] == DEFAULT_DECISION_FILES["dependencies"]


@pytest.mark.parametrize(
    "text", ["hooks: {decision_files: {secrets: ['*.pem']}}", "hooks: {detect: yes}"]
)
def test_unknown_hook_settings_are_errors(tmp_path, text):
    with pytest.raises(ConfigError):
        load_policy(write(tmp_path / "p.yaml", text))


def test_the_starter_policy_documents_the_hooks():
    assert "hooks:" in STARTER_POLICY
