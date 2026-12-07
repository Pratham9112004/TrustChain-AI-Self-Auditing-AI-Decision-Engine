"""Repository layout and package dependency rules (ADR-001, ADR-002).

The rules are checked on the source (AST), so they hold even for code no test imports.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

INTERNAL = {"core", "plugins", "sdk", "api", "cli", "simulator", "demos", "tests", "evals"}

#: What each package may import from the project (prefix match on dotted module names).
ALLOWED: dict[str, set[str]] = {
    # The auditor core is domain-agnostic and knows nothing about agents or ground truth.
    "core": {"core"},
    # Domain plugins build on the core.
    "plugins": {"core", "plugins"},
    # The agent-side SDK sees only the public contracts, never auditor internals.
    "sdk": {"core.contracts", "sdk"},
    # The service wires core and plugins together.
    "api": {"core", "plugins", "api"},
    # Operator tools (verify the log, replay audits) wire core and the shipped plugins.
    "cli": {"core", "plugins", "cli"},
    # Offline evaluations run the auditor on labelled data; they never see the simulator.
    "evals": {"core", "plugins", "evals"},
    # The simulator emits contract objects; nothing may import it (it holds ground truth).
    "simulator": {"core.contracts", "simulator"},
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
    src = "import simulator.truth\nfrom core.engine import x\nfrom core.contracts import y\n"
    assert violations("sdk", src) == ["simulator.truth", "core.engine"]
    assert violations("core", "from plugins.loan import rules") == ["plugins.loan"]
    assert violations("core", "from . import sibling\nimport json") == []
    assert violations("api", "from core.contracts import AuditTrace") == []


@pytest.mark.parametrize(
    "path",
    [
        "core/contracts",
        "core/engine/stages",
        "core/engine/artifacts.py",
        "core/contracts/summary.py",
        "core/explain/template.py",
        "core/explain/llm.py",
        "core/ledger/log.py",
        "core/replay/replay.py",
        "cli/main.py",
        "cli/catalog.py",
        "demos/phase6_verdict.py",
        "docs/PHASE6_DECISIONS.md",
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
        "core/verification/llm/entailment.py",
        "core/verification/llm/citations.py",
        "core/verification/llm/cache.py",
        "plugins/llm/anthropic.py",
        "plugins/verification_packs/expense.yaml",
        "plugins/verification_packs/loan.yaml",
        "evals/claim_verification/dataset.py",
        "plugins/policy_packs",
        "plugins/policy_packs/expense.yaml",
        "plugins/policy_packs/loan.yaml",
        "plugins/source_priors/loan.yaml",
        "core/conflicts/detect.py",
        "core/policy/pack.py",
        "core/policy/evaluate.py",
        "core/policy/missing.py",
        "core/verification/usable.py",
        "demos/phase4_policy.py",
        "docs/PHASE4_DECISIONS.md",
        "docs/PHASE7_DECISIONS.md",
        "docs/reports/phase7_learning.md",
        "docs/reports/phase7/longitudinal.csv",
        "docs/schemas/feedback_result.schema.json",
        "core/feedback/loop.py",
        "core/contracts/calibration.py",
        "core/contracts/learning.py",
        "plugins/outcomes/loan.py",
        "plugins/outcomes/decision.py",
        "simulator/loan_world.py",
        "demos/phase7_learning.py",
        "core/contracts/attribution.py",
        "core/attribution",
        "core/attribution/counterfactual.py",
        "core/attribution/engine.py",
        "core/attribution/variants.py",
        "core/attribution/report.py",
        "core/attribution/store.py",
        "plugins/attribution/loan.yaml",
        "plugins/attribution/expense.yaml",
        "simulator/planted_loans.py",
        "demos/loan_agents.py",
        "demos/phase8_attribution.py",
        "docs/PHASE8_DECISIONS.md",
        "docs/reports/phase8_attribution.md",
        "docs/reports/phase8/planted.csv",
        "docs/examples/error_attribution.example.json",
        "simulator/refund_world.py",
        "simulator/code_review_world.py",
        "simulator/support_qa_world.py",
        "plugins/adapters/refund_case.py",
        "plugins/adapters/code_review_case.py",
        "plugins/adapters/support_case.py",
        "plugins/outcomes/refund.py",
        "plugins/outcomes/code_review.py",
        "plugins/outcomes/support_qa.py",
        "plugins/policy_packs/refund.yaml",
        "plugins/policy_packs/code_review.yaml",
        "plugins/policy_packs/support_qa.yaml",
        "plugins/verification_packs/refund.yaml",
        "plugins/verification_packs/code_review.yaml",
        "plugins/verification_packs/support_qa.yaml",
        "plugins/source_priors/refund.yaml",
        "plugins/source_priors/code_review.yaml",
        "plugins/source_priors/support_qa.yaml",
        "plugins/attribution/refund.yaml",
        "plugins/attribution/code_review.yaml",
        "plugins/attribution/support_qa.yaml",
        "demos/phase9",
        "demos/phase9_domains.py",
        "demos/phase9_report.py",
        "docs/PHASE9_DECISIONS.md",
        "docs/reports/phase9_domains.md",
        "docs/reports/phase9/cases.csv",
        "plugins/adapters",
        "plugins/adapters/text_document.py",
        "plugins/adapters/tool_output.py",
        "plugins/adapters/db_row.py",
        "plugins/adapters/api_response.py",
        "plugins/source_priors/expense.yaml",
        "sdk/decorator.py",
        "sdk/transport.py",
        "api/app.py",
        "demos/mock_agent.py",
        "demos/phase2_evidence.py",
        "simulator",
        "frontend",
        "docs/ARCHITECTURE.md",
        "docs/DECISIONS.md",
        "docs/schemas/audit_trace.schema.json",
        "docs/schemas/audited_decision.schema.json",
        "docs/examples/audit_trace.example.json",
        "Makefile",
        "pyproject.toml",
        ".github/workflows/ci.yml",
    ],
)
def test_repository_layout(path):
    assert (ROOT / path).exists(), f"missing {path}"


@pytest.mark.parametrize(
    "package",
    [
        "core.verification",
        "core.conflicts",
        "core.policy",
        "core.explain",
        "core.ledger",
        "core.feedback",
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
