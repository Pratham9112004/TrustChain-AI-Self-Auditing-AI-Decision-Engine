"""TrustChain command line: verify the audit log, replay stored audits.

    uv run python -m cli verify --db audit.db [--expect-head sha256:...]
    uv run python -m cli replay --db audit.db TRACE_ID [TRACE_ID ...] [--live-store]
    uv run python -m cli replay --db audit.db --all

Exit codes: 0 when the log verifies / every replay is identical, 1 otherwise, 2 for a
usage error (e.g. no such database file).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from cli.catalog import pipeline_for
from core.evidence import SqlEvidenceStore
from core.graph import GraphRepository
from core.ledger import verify_log
from core.replay import replay
from core.storage import Database


class UsageError(Exception):
    """A bad command line (exit code 2)."""


def _open(path: str) -> Database:
    if not Path(path).is_file():
        raise UsageError(f"error: no database file at {path}")
    return Database.at(path)


def cmd_verify(args: argparse.Namespace) -> int:
    with _open(args.db) as db:
        report = verify_log(db, expect_head=args.expect_head)
    print(report.render())
    return 0 if report.ok else 1


def cmd_replay(args: argparse.Namespace) -> int:
    ok = True
    with _open(args.db) as db:
        repo = GraphRepository(db)
        ids = repo.trace_ids() if args.all else tuple(args.trace_ids)
        if not ids:
            print("nothing to replay: give trace IDs or --all")
            return 1
        for trace_id in ids:
            try:
                trace = repo.load_trace(trace_id)
            except KeyError:
                print(f"replay of {trace_id}: FAILED\n  error: no stored trace {trace_id}")
                ok = False
                continue
            except ValidationError as exc:
                print(
                    f"replay of {trace_id}: FAILED\n  error: the stored trace is invalid "
                    f"({exc.error_count()} error(s)); run `verify`"
                )
                ok = False
                continue
            live = SqlEvidenceStore(db) if args.live_store else None
            report = replay(trace, lambda store, t=trace: pipeline_for(t, store, db), store=live)
            print(report.render())
            ok = ok and report.identical
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m cli", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    v = sub.add_parser("verify", help="verify the hash-chained audit log and what it covers")
    v.add_argument("--db", required=True, help="SQLite audit database file")
    v.add_argument(
        "--expect-head",
        help="an entry hash recorded earlier; it must still be in the chain (catches truncation)",
    )
    v.set_defaults(func=cmd_verify)

    r = sub.add_parser("replay", help="re-run stored audits and compare with their traces")
    r.add_argument("--db", required=True, help="SQLite audit database file")
    r.add_argument("trace_ids", nargs="*", metavar="TRACE_ID")
    r.add_argument("--all", action="store_true", help="replay every stored trace")
    r.add_argument(
        "--live-store",
        action="store_true",
        help="resolve evidence from the database's evidence store instead of the trace",
    )
    r.set_defaults(func=cmd_replay)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except UsageError as exc:
        print(exc, file=sys.stderr)
        return 2
