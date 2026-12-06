"""Phase 6 demo: the four verdicts, a tamper-evident audit log, and replay.

    uv run python -m demos.phase6_verdict [--db audit.db]

Five loan proposals go through the real adapters, the loan verification and policy
packs, and the loan source priors. Every artifact a stage produces is written to the
database as it runs, and the trace is assembled only from what was stored:

- ``clean``: everything supported, nothing against it -> ALLOW;
- ``unsupported claim``: the same file plus a claim that cites nothing -> ALLOW_WITH_WARNINGS;
- ``thin file``: rules can't be evaluated, a rule requires review -> ESCALATE_TO_HUMAN;
- ``conflicting file, approve``: approving breaks hard limits -> BLOCK;
- ``conflicting file, deny``: the same file, but the agent proposes to deny. The DTI
  limit only rules out approving, so for a denial it becomes a warning
  (``policy_deny_agreed``). The agent also ran a forbidden hard credit pull, though,
  and a forbidden tool breaks the process whatever is proposed -> still BLOCK.

Each verdict comes with a plain-language summary whose every sentence cites trace nodes,
checked against the trace. Every stored trace gets an entry in the hash-chained audit
log. Then the demo:

1. verifies the log (OK);
2. replays every stored audit from its trace alone, rebuilding the auditor from the
   versions it records (IDENTICAL);
3. on a copy of the database: an in-place UPDATE is refused by the append-only trigger;
   an attacker who drops the trigger and edits a stored trace is caught by ``verify``
   at that trace's log entry (FAILED).

Exit code 0 only if every verdict, the verification, the replays and the tamper check
come out as stated above.
"""

from __future__ import annotations

import argparse
import shutil
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import update
from sqlalchemy.exc import DatabaseError

from cli.catalog import pipeline_for
from core.contracts import AuditedDecision, Decision, DecisionProposal, VerdictCode
from core.engine import SqlArtifactStore, default_pipeline
from core.evidence import SqlEvidenceStore
from core.evidence.reliability import SourceRegistry
from core.graph import GraphRepository
from core.ledger import LogReport, verify_log
from core.policy.pack import PolicyRegistry
from core.replay import ReplayReport, replay
from core.storage import Database
from core.storage import schema as t
from core.verification.pack import PackRegistry
from demos.phase4_policy import PLUGINS, SUBMITTED, conflicting_file, thin_file
from demos.phase5_confidence import PRIORS, clean_file

LOGGED = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)


@dataclass(frozen=True)
class Case:
    name: str
    expected: VerdictCode
    build: Callable[[SqlEvidenceStore], DecisionProposal]


def _deny(p: DecisionProposal) -> DecisionProposal:
    return p.model_copy(update={"id": f"{p.id}_deny", "proposed_decision": Decision.DENY})


CASES = (
    Case("clean", VerdictCode.ALLOW, clean_file),
    Case(
        "unsupported claim",
        VerdictCode.ALLOW_WITH_WARNINGS,
        lambda s: clean_file(s, extra_claim=True),
    ),
    Case("thin file", VerdictCode.ESCALATE_TO_HUMAN, thin_file),
    Case("conflicting file, approve", VerdictCode.BLOCK, conflicting_file),
    Case(
        "conflicting file, deny",
        VerdictCode.BLOCK,
        lambda s: _deny(conflicting_file(s)),
    ),
)


@dataclass(frozen=True)
class Outcome:
    results: dict[str, AuditedDecision]
    artifacts: int
    log: LogReport
    replays: tuple[ReplayReport, ...]
    trigger_refused: bool
    tampered: LogReport
    tampered_seq: int


def run(db: Database) -> dict[str, AuditedDecision]:
    """Audit every case into ``db`` (evidence, artifacts, traces and the log)."""
    evidence = SqlEvidenceStore(db)
    repo = GraphRepository(db, clock=lambda: LOGGED)
    pipeline = default_pipeline(
        evidence,
        policies=PolicyRegistry.from_dir(PLUGINS / "policy_packs"),
        packs=PackRegistry.from_dir(PLUGINS / "verification_packs"),
        reliability=SourceRegistry.from_yaml(PRIORS),
        clock=lambda: SUBMITTED,
        artifacts=SqlArtifactStore(db),
    )
    results: dict[str, AuditedDecision] = {}
    for case in CASES:
        result = pipeline.audit(case.build(evidence))
        repo.save(result.trace)
        results[case.name] = result
    return results


def replay_all(db: Database) -> tuple[ReplayReport, ...]:
    """Replay each stored trace with the auditor its component versions name."""
    repo = GraphRepository(db)
    reports = []
    for trace_id in repo.trace_ids():
        trace = repo.load_trace(trace_id)
        reports.append(replay(trace, lambda store, tr=trace: pipeline_for(tr, store, db)))
    return tuple(reports)


def tamper(path: Path, trace_id: str) -> bool:
    """Edit a stored trace in the file at ``path``, as an attacker with file access
    would. Returns whether the append-only trigger refused the plain UPDATE first."""
    with Database.at(str(path)) as db:
        with db.engine.connect() as conn:
            text = conn.execute(t.traces.select().where(t.traces.c.trace_id == trace_id)).one().json
        forged = text.replace('"proposed_decision":"approve"', '"proposed_decision":"deny"')
        edit = update(t.traces).where(t.traces.c.trace_id == trace_id).values(json=forged)
        try:
            with db.engine.begin() as conn:
                conn.execute(edit)
            refused = False
        except DatabaseError:
            refused = True
        with db.engine.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER traces_no_update")
            conn.execute(edit)
    return refused


@contextmanager
def _database_file(path: str | None) -> Iterator[Path]:
    if path is not None:
        target = Path(path)
        if target.exists():
            raise SystemExit(f"{target} already exists; give a new file name")
        yield target
        return
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp) / "audit.db"


def execute(path: Path) -> Outcome:
    with Database.at(str(path)) as db:
        results = run(db)
        with db.engine.connect() as conn:
            artifacts = conn.execute(t.audit_artifacts.select()).all()
        log = verify_log(db)
        replays = replay_all(db)
    victim = results["conflicting file, approve"].trace.trace_id
    copy = path.with_name(path.stem + ".tampered" + path.suffix)
    shutil.copyfile(path, copy)
    refused = tamper(copy, victim)
    with Database.at(str(copy)) as db:
        tampered = verify_log(db)
        seq = next(e.seq for e in GraphRepository(db).log.entries() if e.ref_id == victim)
    return Outcome(results, len(artifacts), log, replays, refused, tampered, seq)


def mismatches(o: Outcome) -> list[str]:
    problems = [
        f"{c.name}: expected {c.expected.name}, got {o.results[c.name].verdict.name}"
        for c in CASES
        if o.results[c.name].verdict is not c.expected
    ]
    for name, r in o.results.items():
        s = r.trace.summary
        if s is None or s.generator != "template" or r.verdict.name not in s.text:
            problems.append(f"{name}: summary missing or does not name the verdict")
    deny = o.results["conflicting file, deny"].trace
    rule_of = {pr.id: pr.rule_id for pr in deny.policy_results}
    agreed = {
        rule_of[w.subject] for w in deny.verdict.warnings if w.code.value == "policy_deny_agreed"
    }
    violated = {rule_of[b.subject] for b in deny.verdict.blockers if b.code.value == "policy_deny"}
    if agreed != {"rule_loan.max_dti"} or violated != {"rule_loan.no_hard_pull"}:
        problems.append(
            f"deny case: expected max_dti agreed and no_hard_pull violated, got "
            f"{sorted(agreed)} agreed, {sorted(violated)} violated"
        )
    if not o.log.ok or o.log.entries != len(CASES):
        problems.append(f"log did not verify with {len(CASES)} entries")
    problems += [f"replay {r.trace_id}: {r.status.value}" for r in o.replays if not r.identical]
    if len(o.replays) != len(CASES):
        problems.append(f"replayed {len(o.replays)} audits, expected {len(CASES)}")
    if not o.trigger_refused:
        problems.append("the append-only trigger did not refuse an in-place UPDATE")
    if o.tampered.ok or o.tampered.first_bad_seq != o.tampered_seq:
        problems.append(f"tampering was not caught at seq {o.tampered_seq}: {o.tampered.render()}")
    return problems


def render(o: Outcome) -> str:
    lines = []
    for name, r in o.results.items():
        vd = r.trace.verdict
        lines += [
            f"== {name}: agent proposed {r.proposed_decision.value} -> {r.verdict.name} "
            f"({len(vd.blockers)} blocker(s), {len(vd.warnings)} warning(s))",
            f"   {r.trace.summary.text if r.trace.summary else '(no summary)'}",
        ]
    lines += [
        "",
        f"{o.artifacts} stage artifacts stored; every trace was assembled from them.",
        "",
        "1. " + o.log.render(),
        "",
        "2. " + "\n   ".join(r.render() for r in o.replays),
        "",
        "3. in-place UPDATE of a stored trace: "
        + ("refused (append-only)" if o.trigger_refused else "NOT refused"),
        "   after dropping the trigger and editing the BLOCK trace:",
        "   " + o.tampered.render().replace("\n", "\n   "),
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", help="keep the audit database at this (new) file")
    args = parser.parse_args(argv)
    with _database_file(args.db) as path:
        outcome = execute(path)
        print(render(outcome))
    problems = mismatches(outcome)
    for problem in problems:
        print(f"MISMATCH {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
