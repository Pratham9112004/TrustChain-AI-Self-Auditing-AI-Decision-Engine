.PHONY: install lint format test test-slow coverage schema check precommit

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

test-slow: ## Minutes-long regeneration checks (Phase 7 longitudinal, Phase 8 planted-cause reports)
	uv run pytest -m slow

coverage: ## Every test with line+branch coverage (fails under the threshold in pyproject)
	uv run pytest --cov --cov-report=term-missing

schema:   ## Regenerate JSON Schemas in docs/schemas/
	uv run python -m core.contracts.export_schema

check: lint coverage test-slow  ## What CI runs (tests include a schema drift check)

precommit:
	uv run pre-commit install
