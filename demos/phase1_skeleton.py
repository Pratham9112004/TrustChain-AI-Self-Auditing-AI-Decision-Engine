"""Phase 1 demo: the mock agent, audited through the SDK both in-process and over REST.

    uv run python -m demos.phase1_skeleton                 # starts its own local server
    uv run python -m demos.phase1_skeleton --show-trace    # also prints the full trace JSON

To use a server you started yourself, run the same seeded app:

    uv run uvicorn demos.phase1_skeleton:demo_app --factory --port 8000
    uv run python -m demos.phase1_skeleton --url http://127.0.0.1:8000

Both paths must produce the same audit (equal ``replay_view()``); the exit code is 1 if
they don't.
"""

from __future__ import annotations

import argparse
import socket
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

import uvicorn
from fastapi import FastAPI

from api.app import create_app
from core.contracts import AuditedDecision
from core.engine import AuditPipeline, default_pipeline
from demos.mock_agent import propose, seed_store
from sdk import HttpAuditor, InProcessAuditor, audited


def build_pipeline() -> AuditPipeline:
    return default_pipeline(seed_store())


def demo_app() -> FastAPI:
    """ASGI factory for ``uvicorn --factory``: the API over the seeded demo store."""
    return create_app(build_pipeline())


@contextmanager
def serve_in_thread(app: FastAPI, startup_timeout: float = 10.0) -> Iterator[str]:
    """Run ``app`` on a free localhost port in a background thread; yield its base URL."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + startup_timeout
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("demo server did not start")
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=startup_timeout)
        sock.close()


def audit_over_rest(url: str) -> AuditedDecision:
    with HttpAuditor(url) as auditor:
        return audited(auditor)(propose)()


def summarize(label: str, result: AuditedDecision) -> str:
    v = result.trace.verdict
    blockers = ", ".join(f"{b.code.value}({b.subject or '-'})" for b in v.blockers) or "none"
    lines = [
        f"== {label}",
        f"   trace      {result.trace_id}",
        f"   proposed   {v.proposed_decision.value}",
        f"   verdict    {result.verdict.name}   (may execute: {result.may_execute}; "
        f"requires human: {result.requires_human})",
        f"   blockers   {blockers}",
        "   warnings   "
        + (", ".join(f"{w.code.value}({w.subject})" for w in v.warnings) or "none"),
        "   steps      " + " -> ".join(s.kind.value for s in result.trace.steps),
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", help="audit against this running server instead of a local one")
    parser.add_argument("--show-trace", action="store_true", help="print the REST trace JSON")
    args = parser.parse_args(argv)

    pipeline = build_pipeline()
    local = audited(InProcessAuditor(pipeline.audit))(propose)()
    print(summarize("SDK, in-process", local))

    if args.url:
        remote = audit_over_rest(args.url)
    else:
        with serve_in_thread(create_app(pipeline)) as url:
            remote = audit_over_rest(url)
    print(summarize("SDK over REST (POST /audit)", remote))

    if args.show_trace:
        print(remote.trace.model_dump_json(indent=2))

    same = local.trace.replay_view() == remote.trace.replay_view()
    print(f"\nSame audit on both paths (replay view): {same}")
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main())
