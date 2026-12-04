"""Fixtures for the contract tests (builders live in builders.py)."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from core.contracts import AuditTrace
from tests.contracts.builders import load_example, minimal_trace_dict


@pytest.fixture
def minimal() -> dict[str, Any]:
    return minimal_trace_dict()


@pytest.fixture
def example() -> dict[str, Any]:
    return load_example("audit_trace")


@pytest.fixture
def example_trace() -> AuditTrace:
    return AuditTrace.model_validate(load_example("audit_trace"))


@pytest.fixture
def proposal(minimal) -> dict[str, Any]:
    return copy.deepcopy(minimal["proposal"])
