"""TrustChain command line: answer and browse audits, verify the log, replay, attribute.

    trustchain pending | approve AUDIT_ID | reject AUDIT_ID      (see cli/project.py)
    trustchain outcome AUDIT_ID STATUS [--fact FIELD=VALUE]
    trustchain audits list | show | share | unshare | rebuild
    trustchain verify [--project DIR | --db audit.db] [--expect-head sha256:...]
    trustchain replay [--project DIR | --db audit.db] TRACE_ID [...] [--live-store]
    trustchain replay --db audit.db --all [--plugins DIR]
    trustchain attribute [--project DIR] --all [--save] [--report]
    trustchain attribute --db audit.db --all [--save] [--report] [--plugins DIR]
    trustchain attribute [--project DIR | --db audit.db] --verify

``trustchain`` is the installed script; ``uv run python -m cli`` is the same. Without
``--db``, ``verify`` and ``replay`` use the project's ``.trustchain/audit.db``, and
``replay`` rebuilds the project's effective packs (the built-in decision pack plus its
``.trustchain/policy.yaml``; an audit made under an older policy file reports the
version mismatch).

``--plugins`` names the directory whose packs, priors and attribution settings the
audits were made with (``policy_packs/``, ``verification_packs/``, ``source_priors/``,
``attribution/``); it defaults to the shipped ``plugins/``.

Without ``--db``, ``attribute`` works on the project's own audits with the project's
effective packs and the decision pack's attribution settings. ``attribute`` works in
production mode (the facts the outcomes revealed, realized-regret
policy backtests, agent errors read from the trace). ``--verify`` re-derives every stored
production attribution: one made on the same judged history must come out the same.

Exit codes: 0 when the log verifies / every replay is identical / every attribution
re-derives, 1 otherwise, 2 for a usage error (e.g. no such database file or plugin
directory).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import ValidationError

from cli.catalog import PLUGINS, ProjectPacks, pipeline_for
from cli.project import PROJECT_ERRORS, add_commands
from core.attribution import (
    AttributionEngine,
    AttributionRegistry,
    AttributionStore,
    ProductionReference,
    build_report,
)
from core.contracts import AuditTrace, ErrorAttribution, ReferenceMode
from core.engine import AuditPipeline, InMemoryEvidenceStore
from core.evidence import SqlEvidenceStore
from core.evidence.reliability import SourceRegistry
from core.feedback import LearningLoop
from core.graph import GraphRepository
from core.ledger import verify_log
from core.replay import replay
from core.storage import Database
from core.verification.pack import PackRegistry
from plugins.outcomes import default_outcome_adapters
from trustchain.config import DECISION_PACK, ProjectPaths, load_policy

PLUGINS_HELP = "plugin directory the audits were made with (default: the shipped plugins/)"


class UsageError(Exception):
    """A bad command line (exit code 2)."""


def _open(path: str) -> Database:
    if not Path(path).is_file():
        raise UsageError(f"error: no database file at {path}")
    return Database.at(path)


def _db_path(args: argparse.Namespace) -> str:
    return args.db or str(ProjectPaths(args.project).db)


def _plugins(path: str | Path) -> Path:
    if not Path(path).is_dir():
        raise UsageError(f"error: no plugins directory at {path}")
    return Path(path)


def cmd_verify(args: argparse.Namespace) -> int:
    with _open(_db_path(args)) as db:
        report = verify_log(db, expect_head=args.expect_head)
    print(report.render())
    return 0 if report.ok else 1


def cmd_replay(args: argparse.Namespace) -> int:
    ok = True
    plugins = _plugins(args.plugins)
    project = None
    if args.db is None:
        project = ProjectPacks(load_policy(ProjectPaths(args.project).policy))
    with _open(_db_path(args)) as db:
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
            report = replay(
                trace,
                lambda store, t=trace: pipeline_for(t, store, db, plugins=plugins, project=project),
                store=live,
            )
            print(report.render())
            ok = ok and report.identical
    return 0 if ok else 1


def _engine(
    db: Database, repo: GraphRepository, plugins: Path, project: ProjectPacks | None = None
) -> AttributionEngine:
    packs = (
        project.verification
        if project is not None
        else PackRegistry.from_dir(plugins / "verification_packs")
    )
    # the base priors only matter for future audits; attribution reads the stored history
    loop = LearningLoop(repo, SourceRegistry(), default_outcome_adapters(), packs=packs)
    cache: dict[str, AuditPipeline] = {}

    def made_with(trace: AuditTrace) -> AuditPipeline:
        key = trace.component_versions.model_dump_json()
        if key not in cache:
            cache[key] = pipeline_for(
                trace, InMemoryEvidenceStore(), db, plugins=plugins, project=project
            )
        return cache[key]

    settings_dir = (DECISION_PACK if project is not None else plugins) / "attribution"
    return AttributionEngine(
        loop,
        made_with,
        settings=AttributionRegistry.from_dir(settings_dir),
        reference=ProductionReference(),
        store=AttributionStore(repo),
    )


def _line(a: ErrorAttribution) -> str:
    causes = ", ".join(f"{c.concern.value}:{c.category.value} {c.weight:.2f}" for c in a.causes)
    top = a.primary.value if a.primary else "-"
    return f"{a.trace_id}: {top} (regret {a.regret:g}) [{causes}]"


def cmd_attribute(args: argparse.Namespace) -> int:
    plugins = _plugins(args.plugins)
    project = None
    if args.db is None:
        project = ProjectPacks(load_policy(ProjectPaths(args.project).policy))
    with _open(_db_path(args)) as db:
        repo = GraphRepository(db)
        engine = _engine(db, repo, plugins, project)
        if args.verify:
            return _verify_attributions(engine)
        if not args.all and not args.trace_ids:
            print("nothing to attribute: give trace IDs or --all")
            return 1
        batch = engine.run(None if args.all else list(args.trace_ids), save=args.save)
        for a in batch.attributions:
            print(_line(a))
        for skipped in batch.skipped:
            print(f"{skipped.trace_id}: skipped ({skipped.reason})")
        print(
            f"{len(batch.attributions)} attributed, {batch.correct} right, "
            f"{batch.mandated} escalated as the policy requires, {len(batch.skipped)} skipped"
            + (f"; {batch.stored} stored" if args.save else "")
        )
        if args.report:
            agents = {}
            for a in batch.attributions:
                p = repo.load_trace(a.trace_id).proposal
                agents[a.trace_id] = f"{p.agent_id}@{p.agent_version}"
            report = build_report(batch.attributions, agents=agents)
            print(f"total regret {report.total_regret:g}")
            for c in report.by_cause:
                print(f"  {c.category.value:22s} regret {c.regret:8.2f}  share {c.share:6.1%}")
            for r in report.recommendations:
                print(f"{r.rank}. [{r.category.value}] {r.finding}\n   -> {r.action}")
        return 1 if batch.skipped else 0


def _verify_attributions(engine: AttributionEngine) -> int:
    assert engine.store is not None
    stored = engine.store.all(ReferenceMode.PRODUCTION)
    if not stored:
        print("no stored production attributions")
        return 0
    batch = engine.run([a.trace_id for a in stored], save=False)
    fresh = {a.trace_id: a for a in batch.attributions}
    ok = True
    for a in stored:
        now = fresh.get(a.trace_id)
        if now is not None and now.id != a.id:
            print(
                f"{a.id}: made on {a.history_size} judged audits, now {now.history_size}: "
                "not comparable (run again to add a current one)"
            )
            continue
        same = now is not None and now.model_copy(update={"created_at": a.created_at}) == a
        print(f"{a.id}: {'identical' if same else 'DIFFERS'}")
        ok = ok and same
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trustchain", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    add_commands(sub)

    v = sub.add_parser("verify", help="verify the hash-chained audit log and what it covers")
    v.add_argument("--db", help="SQLite audit database file (default: the project's)")
    v.add_argument("--project", default=".", help="the project directory (default: .)")
    v.add_argument(
        "--expect-head",
        help="an entry hash recorded earlier; it must still be in the chain (catches truncation)",
    )
    v.set_defaults(func=cmd_verify)

    r = sub.add_parser("replay", help="re-run stored audits and compare with their traces")
    r.add_argument("--db", help="SQLite audit database file (default: the project's)")
    r.add_argument("--project", default=".", help="the project directory (default: .)")
    r.add_argument("trace_ids", nargs="*", metavar="TRACE_ID")
    r.add_argument("--all", action="store_true", help="replay every stored trace")
    r.add_argument(
        "--live-store",
        action="store_true",
        help="resolve evidence from the database's evidence store instead of the trace",
    )
    r.add_argument("--plugins", default=str(PLUGINS), help=PLUGINS_HELP)
    r.set_defaults(func=cmd_replay)

    a = sub.add_parser("attribute", help="attribute judged audits to causes (production mode)")
    a.add_argument("--db", help="SQLite audit database file (default: the project's)")
    a.add_argument("--project", default=".", help="the project directory (default: .)")
    a.add_argument("trace_ids", nargs="*", metavar="TRACE_ID")
    a.add_argument("--all", action="store_true", help="every audit with an outcome")
    a.add_argument("--save", action="store_true", help="store them (and log them)")
    a.add_argument("--report", action="store_true", help="aggregate by cause, recommend")
    a.add_argument(
        "--verify", action="store_true", help="re-derive the stored attributions and compare"
    )
    a.add_argument("--plugins", default=str(PLUGINS), help=PLUGINS_HELP)
    a.set_defaults(func=cmd_attribute)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    ask: Callable[[str], str] = input,
    interactive: Callable[[], bool] = lambda: sys.stdin.isatty(),
) -> int:
    """Run one command. ``ask`` and ``interactive`` are how commands only a person may
    run read their confirmation (tests replace them)."""
    args = build_parser().parse_args(argv)
    args.ask, args.interactive = ask, interactive
    try:
        return int(args.func(args))
    except UsageError as exc:
        print(exc, file=sys.stderr)
        return 2
    except PROJECT_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def main_exit() -> None:  # pragma: no cover - the installed `trustchain` script
    sys.exit(main())
