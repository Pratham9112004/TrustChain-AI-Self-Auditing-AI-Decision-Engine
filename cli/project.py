"""Project commands: answer pending audits and manage audit records (ADR-059/060).

    trustchain pending                          # decisions waiting for a person
    trustchain approve AUDIT_ID [--note TEXT]   # interactive terminal only
    trustchain reject AUDIT_ID [--note TEXT]    # interactive terminal only
    trustchain outcome AUDIT_ID STATUS [--note TEXT] [--fact FIELD=VALUE ...]
                                                # interactive terminal only
    trustchain audits list [--status S]
    trustchain audits show AUDIT_ID
    trustchain audits share AUDIT_ID            # interactive terminal only
    trustchain audits unshare AUDIT_ID [--reason TEXT]
    trustchain audits rebuild                   # re-render every record from the database

They act on the project in ``--project`` (default: the working directory).

A person's answer must come from the person, not from the agent (principle 11). So
``approve``, ``reject``, ``outcome`` and ``share`` refuse to run without an interactive
terminal,
and ask the user to type part of the audit ID before acting. This stops an agent that
runs shell commands without a terminal; it is not a defence against one that drives a
pseudo-terminal, which is why the action pack also denies these commands outright.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from collections.abc import Callable

from core.contracts import (
    ApprovalChannel,
    HumanChoice,
    OutcomeReporter,
    OutcomeStatus,
    Visibility,
    VisibilityActor,
)
from trustchain.config import ConfigError
from trustchain.records import AuditState, Status
from trustchain.service import TrustChain, TrustChainError, verdict_line

CONFIRM_CHARS = 6

Ask = Callable[[str], str]


class NotInteractive(Exception):
    """A command only a person at a terminal may run."""


def _open(args: argparse.Namespace) -> TrustChain:
    return TrustChain(args.project)


def _row(s: AuditState) -> str:
    when = s.trace.proposal.submitted_at.strftime("%Y-%m-%d %H:%M")
    return (
        f"{s.audit_id}  {when}  {s.trace.verdict.code.value:<19} {s.status.value:<10} "
        f"{s.visibility.value:<7} {s.title}"
    )


def _confirm(state: AuditState, what: str, ask: Ask, interactive: bool) -> bool:
    if not interactive:
        raise NotInteractive(
            f"`trustchain {what}` must be run by a person in an interactive terminal"
        )
    print(f"{state.title}\n{verdict_line(state)}")
    print(f"Decision: {state.trace.proposal.context.get('decision', '')}")
    tail = state.audit_id[-CONFIRM_CHARS:]
    typed = ask(f"Type {tail!r} (the end of the audit ID) to {what} it: ").strip()
    if typed != tail:
        print("Not confirmed; nothing changed.")
        return False
    return True


def cmd_pending(args: argparse.Namespace) -> int:
    with _open(args) as tc:
        pending = tc.pending()
        if not pending:
            print("No decision is waiting for a person.")
        for s in pending:
            print(_row(s))
    return 0


def _decide(args: argparse.Namespace, choice: HumanChoice) -> int:
    with _open(args) as tc:
        state = tc.state(args.audit_id)
        if state.status is not Status.PENDING:
            print(f"{state.audit_id} is {state.status.value}, not pending.", file=sys.stderr)
            return 1
        if not _confirm(state, choice.value, args.ask, args.interactive()):
            return 1
        state = tc.decide(
            state.audit_id, choice, channel=ApprovalChannel.CLI, actor=getpass.getuser(),
            note=args.note,
        )  # fmt: skip
        print(f"{state.audit_id}: {state.status.value} by {state.decided_by}.")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    return _decide(args, HumanChoice.APPROVE)


def cmd_reject(args: argparse.Namespace) -> int:
    return _decide(args, HumanChoice.REJECT)


def _fact(text: str) -> tuple[str, object]:
    """``FIELD=VALUE``; the value is read as JSON when it parses (numbers, true), else text."""
    field, sep, raw = text.partition("=")
    if not sep or not field.strip():
        raise TrustChainError(f"--fact {text!r}: expected FIELD=VALUE")
    try:
        value: object = json.loads(raw)
    except ValueError:
        value = raw
    if isinstance(value, dict | list):
        raise TrustChainError(f"--fact {text!r}: the value must be a single value")
    return field.strip(), value


def cmd_outcome(args: argparse.Namespace) -> int:
    facts = dict(_fact(f) for f in args.fact or ())
    with _open(args) as tc:
        state = tc.state(args.audit_id)
        print(f"Outcome: {args.status}" + (f"; revealed {facts}" if facts else ""))
        if not _confirm(state, f"report {args.status!r} for", args.ask, args.interactive()):
            return 1
        receipt = tc.report_outcome(
            state.audit_id, OutcomeStatus(args.status), reported_by=OutcomeReporter.USER,
            note=args.note, facts=facts,
        )  # fmt: skip
        print(f"{receipt.state.audit_id}: outcome {args.status} {receipt.why}.")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    with _open(args) as tc:
        states = sorted(
            tc.states(), key=lambda s: (s.trace.proposal.submitted_at, s.audit_id), reverse=True
        )
        shown = [s for s in states if args.status is None or s.status.value == args.status]
        if not shown:
            print("No audits.")
        for s in shown:
            print(_row(s))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    with _open(args) as tc:
        state = tc.state(args.audit_id)
        path = tc.paths.folder(state.visibility) / f"{state.audit_id}.md"
        if not path.exists():
            tc.render(state)
        print(path.read_text(encoding="utf-8"))
    return 0


def cmd_share(args: argparse.Namespace) -> int:
    with _open(args) as tc:
        state = tc.state(args.audit_id)
        if state.visibility is Visibility.SHARED:
            print(f"{state.audit_id} is already shared.")
            return 0
        print(f"Private because: {'; '.join(state.visibility_reasons)}")
        if not _confirm(state, "share", args.ask, args.interactive()):
            return 1
        state = tc.set_visibility(
            state.audit_id, Visibility.SHARED, actor=VisibilityActor.USER,
            reason=f"shared by {getpass.getuser()}",
        )  # fmt: skip
        print(f"{state.audit_id} is now shared: {tc.paths.shared / state.audit_id}.md")
    return 0


def cmd_unshare(args: argparse.Namespace) -> int:
    with _open(args) as tc:
        state = tc.set_visibility(
            args.audit_id, Visibility.PRIVATE, actor=VisibilityActor.USER,
            reason=args.reason or f"made private by {getpass.getuser()}",
        )  # fmt: skip
        print(f"{state.audit_id} is private: {tc.paths.private / state.audit_id}.md")
    return 0


def cmd_rebuild(args: argparse.Namespace) -> int:
    with _open(args) as tc:
        print(f"Rendered {tc.rebuild_records()} audit record(s).")
    return 0


def add_commands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    def project(p: argparse.ArgumentParser) -> None:
        p.add_argument("--project", default=".", help="the project directory (default: .)")

    p = sub.add_parser("pending", help="decisions waiting for a person")
    project(p)
    p.set_defaults(func=cmd_pending)
    for name, func, verb in (("approve", cmd_approve, "approve"), ("reject", cmd_reject, "reject")):
        p = sub.add_parser(name, help=f"{verb} a pending decision (interactive terminal only)")
        project(p)
        p.add_argument("audit_id", metavar="AUDIT_ID")
        p.add_argument("--note", help="why")
        p.set_defaults(func=func)

    p = sub.add_parser(
        "outcome", help="report what happened to a decision (interactive terminal only)"
    )
    project(p)
    p.add_argument("audit_id", metavar="AUDIT_ID")
    p.add_argument("status", choices=[s.value for s in OutcomeStatus])
    p.add_argument("--note", help="what happened")
    p.add_argument(
        "--fact",
        action="append",
        metavar="FIELD=VALUE",
        help="a fact the outcome revealed, e.g. python.requires=>=3.12 (repeatable)",
    )
    p.set_defaults(func=cmd_outcome)

    a = sub.add_parser("audits", help="list, show, share or unshare audit records")
    asub = a.add_subparsers(dest="audits_command", required=True)
    p = asub.add_parser("list", help="this project's audits, newest first")
    project(p)
    p.add_argument("--status", choices=[s.value for s in Status])
    p.set_defaults(func=cmd_list)
    p = asub.add_parser("show", help="print an audit's readable record")
    project(p)
    p.add_argument("audit_id", metavar="AUDIT_ID")
    p.set_defaults(func=cmd_show)
    p = asub.add_parser("share", help="move a private record to shared (interactive only)")
    project(p)
    p.add_argument("audit_id", metavar="AUDIT_ID")
    p.set_defaults(func=cmd_share)
    p = asub.add_parser("unshare", help="move a shared record to private")
    project(p)
    p.add_argument("audit_id", metavar="AUDIT_ID")
    p.add_argument("--reason", help="why it should be private")
    p.set_defaults(func=cmd_unshare)
    p = asub.add_parser("rebuild", help="re-render every record from the database")
    project(p)
    p.set_defaults(func=cmd_rebuild)


PROJECT_ERRORS = (TrustChainError, ConfigError, NotInteractive)
