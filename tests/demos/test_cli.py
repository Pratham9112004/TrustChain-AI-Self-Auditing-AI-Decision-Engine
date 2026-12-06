"""The documented commands, run exactly as a user would: as separate processes."""

from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx2

from core.contracts import VerdictCode
from demos.mock_agent import propose
from sdk import HttpAuditor, audited

ROOT = Path(__file__).resolve().parents[2]
ENV = {**os.environ, "PYTHONIOENCODING": "utf-8"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def uvicorn_server(*target: str) -> Iterator[str]:
    """``python -m uvicorn <target>`` in a subprocess; yields the base URL once healthy."""
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", *target, "--port", str(port), "--log-level", "warning"],
        cwd=ROOT,
        env=ENV,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            if proc.poll() is not None:
                raise RuntimeError(f"server exited: {proc.stderr.read().decode()}")
            try:
                if httpx2.get(f"{url}/health", timeout=1).status_code == 200:
                    break
            except httpx2.TransportError:
                pass
            if time.monotonic() > deadline:
                raise RuntimeError("server did not become healthy")
            time.sleep(0.1)
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        proc.stderr.close()


def run_demo(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "demos.phase1_skeleton", *args],
        cwd=ROOT,
        env=ENV,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def test_demo_module_runs_and_exits_zero():
    done = run_demo()
    assert done.returncode == 0, done.stderr
    assert "Same audit on both paths (replay view): True" in done.stdout


def test_documented_api_server_serves_audits():
    with uvicorn_server("api.app:app") as url, HttpAuditor(url) as auditor:
        assert httpx2.get(f"{url}/openapi.json").status_code == 200
        result = audited(auditor)(propose)()
    assert result.verdict is VerdictCode.ESCALATE_TO_HUMAN
    # this server has an empty store, so even the real receipt does not resolve
    assert result.trace.unresolved_refs == ("ev_manager_email", "ev_receipt_total")


def test_documented_demo_server_and_demo_client_agree():
    with uvicorn_server("demos.phase1_skeleton:demo_app", "--factory") as url:
        done = run_demo("--url", url)
    assert done.returncode == 0, done.stdout + done.stderr


def test_schema_export_module_runs(tmp_path):
    # Run the exporter against a temp dir so the committed schemas are never touched.
    code = (
        "import sys, pathlib; from core.contracts import export_schema as e; "
        "e.SCHEMA_DIR = pathlib.Path(sys.argv[1]); e.main()"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        cwd=ROOT,
        env=ENV,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "audited_decision.schema.json").exists()
