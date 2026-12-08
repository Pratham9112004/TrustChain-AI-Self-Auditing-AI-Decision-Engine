"""A project's TrustChain settings: ``.trustchain/policy.yaml`` over the built-in pack.

The built-in decision pack (``plugins/decision_pack``) holds the rules; a project tunes
them in its policy file, which is the only way a hard rule changes (principle 4)::

    requirements: [README.md, docs/requirements/*.md]   # swept into every audit
    confidential:
      paths: ["finance/*", "*.pem"]      # a decision citing or touching these is private
      keywords: [acquisition, salary]    # ...or mentioning these
    llm: {provider: anthropic, model: claude-sonnet-5-5}   # off unless set
    hooks:
      decision_files: {ci: [".github/workflows/*", "ci/*"]}  # per category, replaces it
    packs:
      architecture:
        disable: [rule_architecture.risks_named]
        override:
          rule_architecture.high_impact_needs_a_person: {on_fail: flag, severity: soft}
        add:
          - {id: rule_architecture.no_new_db, kind: forbidden, ...}
        confidence: {escalation_threshold: 0.6}

Every edit is validated when the file loads, against the same contracts as the built-in
pack; an unknown pack, rule or key is an error, never ignored. The merged packs are
versioned by content hash like any pack, so every audit names the rules it ran with.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError, field_validator

import plugins
from core.contracts import Visibility
from core.contracts.common import Contract, Slug
from core.evidence.reliability import SourceRegistry
from core.policy.pack import PolicyPack, PolicyRegistry
from core.strict_yaml import StrictYamlError, load_strict_yaml
from core.verification.pack import PackRegistry

DECISION_PACK = Path(plugins.__file__).resolve().parent / "decision_pack"
STATE_DIR = ".trustchain"

DEFAULT_REQUIREMENTS = (
    "README.md",
    "README.rst",
    "REQUIREMENTS*",
    "SPEC*",
    "docs/requirements*",
    "docs/adr/*",
    "docs/decisions/*",
)
DEFAULT_CONFIDENTIAL_PATHS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*secret*",
    "*credential*",
    "*password*",
)

#: Files whose edit usually carries a decision, by category (ADR-068). A project's
#: ``hooks.decision_files`` replaces a category's list; an empty list turns it off.
DEFAULT_DECISION_FILES: dict[str, tuple[str, ...]] = {
    "dependencies": (
        "pyproject.toml", "requirements*.txt", "requirements/*.txt", "setup.py", "setup.cfg",
        "Pipfile", "package.json", "Cargo.toml", "go.mod", "Gemfile", "pom.xml",
        "build.gradle", "build.gradle.kts", "composer.json", "*.csproj",
    ),
    "ci": (
        ".github/workflows/*", ".gitlab-ci.yml", ".circleci/*", "azure-pipelines.yml",
        "Jenkinsfile",
    ),
    "infrastructure": (
        "Dockerfile", "Dockerfile.*", "*.dockerfile", "docker-compose*.yml",
        "docker-compose*.yaml", "compose.yml", "compose.yaml", "*.tf", "terraform/*",
        "k8s/*", "kubernetes/*", "helm/*", "deploy/*",
    ),
    "data_schema": (
        "migrations/*", "*/migrations/*", "alembic/*", "alembic/versions/*", "db/migrate/*",
        "schema.sql", "*.prisma",
    ),
}  # fmt: skip

STARTER_POLICY = """\
# TrustChain policy for this project. Everything here is optional; see the README.
#
# requirements: [README.md, docs/requirements*]     # files swept into every audit
# confidential:
#   paths: ["finance/*"]       # audits citing or touching these stay private
#   keywords: [acquisition]    # ...or mentioning these words
# llm: {provider: anthropic, model: claude-sonnet-5-5}   # meaning checks + reviewer
# hooks:
#   decision_files: {ci: [".github/workflows/*"]}   # edits the Stop hook treats as decisions
# packs:
#   architecture:
#     disable: [rule_architecture.risks_named]
#     override:
#       rule_architecture.high_impact_needs_a_person: {on_fail: flag, severity: soft}
"""

GITIGNORE = """\
# Written by TrustChain. The database is local; private audit records never leave
# this machine. Shared records (audits/shared/) may be committed.
audit.db
audit.db-*
audits/private/
cache/
"""


class ConfigError(ValueError):
    """An invalid project policy file."""


class PackEdits(Contract):
    disable: tuple[str, ...] = ()
    override: dict[str, dict[str, Any]] = Field(default_factory=dict)
    add: tuple[dict[str, Any], ...] = ()
    confidence: dict[str, Any] | None = None


class Confidentiality(Contract):
    paths: tuple[str, ...] = DEFAULT_CONFIDENTIAL_PATHS
    keywords: tuple[str, ...] = ()
    default: Visibility = Visibility.SHARED


class LLMProviderName(StrEnum):
    NONE = "none"
    ANTHROPIC = "anthropic"


class LLMSettings(Contract):
    provider: LLMProviderName = LLMProviderName.NONE
    model: str | None = None
    verify: bool = True  # meaning checks of free-text claims
    review: bool = True  # the independent reviewer
    reword: bool = False  # LLM rewording of corrections


DecisionCategory = Literal["dependencies", "ci", "infrastructure", "data_schema"]


class HookSettings(Contract):
    """How the Claude Code hooks treat this project (ADR-068)."""

    decision_files: dict[DecisionCategory, tuple[str, ...]] = Field(
        default_factory=lambda: dict(DEFAULT_DECISION_FILES)  # type: ignore[arg-type]
    )
    detect_undeclared: bool = True

    @field_validator("decision_files", mode="after")
    @classmethod
    def _over_defaults(
        cls, value: dict[DecisionCategory, tuple[str, ...]]
    ) -> dict[DecisionCategory, tuple[str, ...]]:
        return {**DEFAULT_DECISION_FILES, **value}  # type: ignore[dict-item]


class ProjectPolicy(Contract):
    version: Literal[1] = 1
    requirements: tuple[str, ...] = DEFAULT_REQUIREMENTS
    confidential: Confidentiality = Confidentiality()
    llm: LLMSettings = LLMSettings()
    hooks: HookSettings = HookSettings()
    packs: dict[Slug, PackEdits] = Field(default_factory=dict)


class ProjectPaths:
    """Where a project's TrustChain state lives."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.dir = self.root / STATE_DIR
        self.db = self.dir / "audit.db"
        self.policy = self.dir / "policy.yaml"
        self.audits = self.dir / "audits"
        self.shared = self.audits / "shared"
        self.private = self.audits / "private"
        self.gitignore = self.dir / ".gitignore"

    def folder(self, visibility: Visibility) -> Path:
        return self.shared if visibility is Visibility.SHARED else self.private

    def ensure(self) -> None:
        """Create the state directory, its .gitignore and a starter policy, if missing.
        The .gitignore is always rewritten: private records must never be committed."""
        for d in (self.shared, self.private):
            d.mkdir(parents=True, exist_ok=True)
        current = self.gitignore.read_text(encoding="utf-8") if self.gitignore.exists() else None
        if current != GITIGNORE:
            self.gitignore.write_text(GITIGNORE, encoding="utf-8")
        if not self.policy.exists():
            self.policy.write_text(STARTER_POLICY, encoding="utf-8")


def load_policy(path: Path) -> ProjectPolicy:
    if not path.exists():
        return ProjectPolicy()
    try:
        data = load_strict_yaml(path.read_text(encoding="utf-8"), where=str(path))
    except StrictYamlError as exc:
        raise ConfigError(str(exc)) from exc
    if data is None:
        return ProjectPolicy()
    if not isinstance(data, Mapping):
        raise ConfigError(f"{path}: the policy file must be a mapping")
    try:
        return ProjectPolicy.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{path}: invalid policy:\n{exc}") from exc


def _edited(pack: PolicyPack, edits: PackEdits) -> PolicyPack:
    data = pack.model_dump(mode="json", exclude_none=True)
    where = f"packs.{pack.pack}"
    ids = [r["id"] for r in data["rules"]]
    errors = [f"{where}.disable: no rule {r}" for r in edits.disable if r not in ids]
    errors += [f"{where}.override: no rule {r}" for r in edits.override if r not in ids]
    for rid, change in edits.override.items():
        if {"id", "kind"} & set(change):
            errors.append(f"{where}.override.{rid}: id and kind can't be changed")
    if errors:
        raise ConfigError("; ".join(errors))
    rules = []
    for rule in data["rules"]:
        if rule["id"] in edits.disable:
            continue
        rules.append({**rule, **edits.override.get(rule["id"], {})})
    data["rules"] = rules + list(edits.add)
    if edits.confidence is not None:
        data["confidence"] = {**data.get("confidence", {}), **edits.confidence}
    try:
        return PolicyPack.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"{where}: the edited pack is invalid:\n{exc}") from exc


class Packs:
    """The effective packs of a project: the built-in pack with the project's edits."""

    def __init__(self, policy: ProjectPolicy, base: Path = DECISION_PACK) -> None:
        self.base = base
        base_packs = PolicyRegistry.from_dir(base / "policy_packs").packs
        names = {p.pack for p in base_packs}
        unknown = sorted(set(policy.packs) - names)
        if unknown:
            raise ConfigError(f"packs: no built-in pack named {', '.join(unknown)}")
        edited = [_edited(p, policy.packs[p.pack]) if p.pack in policy.packs else p
                  for p in base_packs]  # fmt: skip
        self.policies = PolicyRegistry(edited)
        self.verification = PackRegistry.from_dir(base / "verification_packs")
        self.priors = SourceRegistry.from_yaml(base / "source_priors" / "decision.yaml")
        for p in edited:
            vpack = self.verification.for_task(p.task_kinds[0])
            declared = set(vpack.fields) if vpack else set()
            problems = p.unknown_fields(declared)
            if problems:
                raise ConfigError(f"packs.{p.pack}: " + "; ".join(problems))
