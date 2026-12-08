.PHONY: install lint format test coverage schema eval eval-decisions check precommit

install:  ## Create .venv and install runtime + dev dependencies
	uv sync

lint:     ## Static checks (no changes)
	uv run ruff check .
	uv run ruff format --check .

format:   ## Auto-fix lint + formatting
	uv run ruff check --fix .
	uv run ruff format .

test:     ## Every test
	uv run pytest

coverage: ## Every test with line+branch coverage (fails under the threshold in pyproject)
	uv run pytest --cov --cov-report=term-missing

schema:   ## Regenerate JSON Schemas in docs/schemas/
	uv run python -m core.contracts.export_schema

eval:     ## Claim-verification eval on the test kit's labelled cases (report in eval-report.md)
	uv run python -m evals.claim_verification --cases tests/kit/eval_cases --packs tests/kit/plugins/verification_packs --report eval-report.md

eval-decisions:  ## Decision eval over the built-in decision pack (report in evals/decision_audit/REPORT.md)
	uv run python -m evals.decision_audit --report evals/decision_audit/REPORT.md

check: lint coverage  ## What CI runs (tests include a schema drift check)

precommit:
	uv run pre-commit install
