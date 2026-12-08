from __future__ import annotations

import pytest

from tests.trustchain.builders import make_project, open_project


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path / "proj")


@pytest.fixture
def tc(project, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with open_project(project) as service:
        yield service
