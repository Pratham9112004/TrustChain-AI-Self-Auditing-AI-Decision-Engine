"""Repository layout and package dependency rules (ADR-001, ADR-002).

The rules are checked on the source (AST), so they hold even for code no test imports.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

INTERNAL = {"core", "plugins", "trustchain", "cli", "tests", "evals"}

#: What each package may import from the project (prefix match on dotted module names).
#: Nothing shipped may import ``tests`` (the test kit is a fixture, ADR-048).
ALLOWED: dict[str, set[str]] = {
    # The auditor core is domain-agnostic and knows nothing about agents or ground truth.
    "core": {"core"},
    # Plugins (format and outcome adapters, LLM providers) build on the core.
    "plugins": {"core", "plugins"},
    # The product layer (per-project state, collector, records, MCP server) wires both.
    "trustchain": {"core", "plugins", "trustchain"},
    # The command line: answer and browse audits, verify the log, replay, attribute.
    "cli": {"core", "plugins", "trustchain", "cli"},
    # Offline evaluations run the auditor on labelled data.
    "evals": {"core", "plugins", "trustchain", "evals"},
}


def internal_imports(source: str) -> list[str]:
    """Absolute project modules imported by ``source`` (relative imports stay in-package)."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append(node.module)
    return [m for m in found if m.split(".")[0] in INTERNAL]


def violations(package: str, source: str) -> list[str]:
    allowed = ALLOWED[package]
    return [
        m
        for m in internal_imports(source)
        if not any(m == a or m.startswith(a + ".") for a in allowed)
    ]


@pytest.mark.parametrize("package", sorted(ALLOWED))
def test_package_dependency_rules(package):
    problems = [
        f"{path.relative_to(ROOT)} imports {m}"
        for path in sorted((ROOT / package).rglob("*.py"))
        for m in violations(package, path.read_text(encoding="utf-8"))
    ]
    assert not problems, "\n".join(problems)


def test_checker_catches_violations():
    src = "import tests.kit\nfrom cli.main import x\nfrom core.contracts import y\n"
    assert violations("plugins", src) == ["tests.kit", "cli.main"]
    assert violations("core", "from plugins.outcomes import x") == ["plugins.outcomes"]
    assert violations("core", "from . import sibling\nimport json") == []
    assert violations("evals", "from core.contracts import AuditTrace") == []


def test_removed_packages_stay_removed():
    """The REST service, SDK, simulators, demos and UI went in Phase 10 (ADR-047, ADR-048)."""
    for gone in ("api", "sdk", "simulator", "demos", "frontend"):
        assert not (ROOT / gone).exists(), gone


@pytest.mark.parametrize(
    "path",
    [
        "core/contracts",
        "core/engine/stages",
        "core/engine/artifacts.py",
        "core/contracts/summary.py",
        "core/contracts/attribution.py",
        "core/contracts/calibration.py",
        "core/contracts/learning.py",
        "core/explain/template.py",
        "core/explain/llm.py",
        "core/ledger/log.py",
        "core/replay/replay.py",
        "core/evidence/adapter.py",
        "core/evidence/sql_store.py",
        "core/evidence/reliability.py",
        "core/graph/build.py",
        "core/graph/queries.py",
        "core/graph/persist.py",
        "core/storage/schema.py",
        "core/strict_yaml.py",
        "core/verification/pack.py",
        "core/verification/matching.py",
        "core/verification/observe.py",
        "core/verification/verifier.py",
        "core/verification/omissions.py",
        "core/verification/usable.py",
        "core/verification/llm/entailment.py",
        "core/verification/llm/citations.py",
        "core/verification/llm/cache.py",
        "core/conflicts/detect.py",
        "core/policy/pack.py",
        "core/policy/evaluate.py",
        "core/policy/missing.py",
        "core/feedback/loop.py",
        "core/attribution",
        "core/attribution/counterfactual.py",
        "core/attribution/engine.py",
        "core/attribution/variants.py",
        "core/attribution/report.py",
        "core/attribution/store.py",
        "plugins/adapters/text_document.py",
        "plugins/adapters/tool_output.py",
        "plugins/adapters/db_row.py",
        "plugins/adapters/api_response.py",
        "plugins/llm/anthropic.py",
        "plugins/outcomes/decision.py",
        "plugins/adapters/text_excerpt.py",
        "plugins/adapters/json_document.py",
        "plugins/decision_pack/verification_packs/decision.yaml",
        "plugins/decision_pack/policy_packs/architecture.yaml",
        "plugins/decision_pack/policy_packs/technical.yaml",
        "plugins/decision_pack/policy_packs/project.yaml",
        "plugins/decision_pack/policy_packs/risky_action.yaml",
        "plugins/decision_pack/source_priors/decision.yaml",
        "core/review/llm.py",
        "core/corrections/compute.py",
        "core/corrections/reword.py",
        "core/ledger/events.py",
        "trustchain/submission.py",
        "trustchain/config.py",
        "trustchain/collect.py",
        "trustchain/confidential.py",
        "trustchain/records.py",
        "trustchain/service.py",
        "trustchain/mcp_server.py",
        "core/action_match.py",
        "core/contracts/capture.py",
        "core/ledger/captures.py",
        "trustchain/commands.py",
        "trustchain/claude_code/gate.py",
        "trustchain/claude_code/hooks.py",
        "trustchain/claude_code/detect.py",
        "plugins/decision_pack/attribution/decision.yaml",
        ".claude-plugin/plugin.json",
        ".claude-plugin/marketplace.json",
        "hooks/hooks.json",
        "hooks/run.sh",
        "hooks/setup.sh",
        "skills/trustchain/SKILL.md",
        "cli/main.py",
        "cli/project.py",
        "cli/catalog.py",
        "evals/claim_verification/dataset.py",
        "evals/claim_verification/run.py",
        "tests/kit/plugins/policy_packs/component.yaml",
        "tests/kit/plugins/policy_packs/service.yaml",
        "tests/kit/plugins/verification_packs/component.yaml",
        "tests/kit/plugins/verification_packs/service.yaml",
        "tests/kit/plugins/source_priors/component.yaml",
        "tests/kit/plugins/source_priors/service.yaml",
        "tests/kit/plugins/attribution/component.yaml",
        "tests/kit/plugins/attribution/service.yaml",
        "tests/kit/eval_cases/component",
        "tests/kit/eval_cases/service",
        "tests/kit/world.py",
        "tests/kit/agents.py",
        "tests/kit/learning.py",
        "tests/kit/planted.py",
        "docs/ARCHITECTURE.md",
        "docs/DECISIONS.md",
        "docs/schemas/audit_trace.schema.json",
        "docs/schemas/audited_decision.schema.json",
        "docs/schemas/feedback_result.schema.json",
        "docs/examples/audit_trace.example.json",
        "docs/examples/outcome.example.json",
        "docs/examples/error_attribution.example.json",
        "Makefile",
        "pyproject.toml",
        ".github/workflows/ci.yml",
    ],
)
def test_repository_layout(path):
    assert (ROOT / path).exists(), f"missing {path}"


def test_no_per_phase_decision_logs():
    """Design decisions live in docs/DECISIONS.md only, as short ADRs."""
    assert not sorted((ROOT / "docs").glob("PHASE*_DECISIONS.md"))


@pytest.mark.parametrize(
    "package",
    [
        "core.verification",
        "core.conflicts",
        "core.policy",
        "core.explain",
        "core.ledger",
        "core.feedback",
        "core.review",
        "core.corrections",
    ],
)
def test_audit_logic_never_loads_the_engine(package):
    """Verification, conflict, policy, summary and log logic only; the engine's stages
    import them, never the reverse.

    Checked in a fresh interpreter, so a type-checking-only import is allowed but a
    runtime one (which once caused a circular import) is not.
    """
    import subprocess
    import sys

    code = (
        f"import sys, pkgutil, importlib, {package} as v\n"
        f"for m in pkgutil.walk_packages(v.__path__, '{package}.'):\n"
        "    importlib.import_module(m.name)\n"
        "print(sorted(n for n in sys.modules if n.startswith('core.engine')))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"
