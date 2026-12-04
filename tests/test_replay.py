"""Replay across processes (principle 6 / ADR-010): same inputs + versions => same audit.

In-process replay is tested elsewhere. Here the audit runs in fresh interpreters with
different hash seeds, which would expose any dependence on set or dict iteration order,
object identity or process state.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from core.contracts import canonical_json
from demos.mock_agent import propose
from demos.phase1_skeleton import build_pipeline

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = """
from core.contracts import canonical_json
from demos.mock_agent import propose
from demos.phase1_skeleton import build_pipeline
print(canonical_json(build_pipeline().audit(propose()).trace.replay_view()))
"""


def replay_in_subprocess(hash_seed: str) -> dict:
    env = {**os.environ, "PYTHONHASHSEED": hash_seed}
    out = subprocess.run(
        [sys.executable, "-c", SCRIPT],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=120,
    ).stdout
    return json.loads(out)


def test_audit_is_identical_across_processes_and_hash_seeds():
    here = json.loads(canonical_json(build_pipeline().audit(propose()).trace.replay_view()))
    for seed in ("0", "1", "4242"):
        assert replay_in_subprocess(seed) == here, f"PYTHONHASHSEED={seed}"
