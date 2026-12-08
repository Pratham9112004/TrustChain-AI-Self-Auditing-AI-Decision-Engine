"""Audit state and audit records (ADR-059).

**State** is a fold over the stored verdict and the audit's events, never a mutable
column: ALLOW is approved automatically; BLOCK is blocked; anything else is pending
until a person approves or rejects it; a revision supersedes an audit that was not
approved; the last visibility event says where its record lives.

**Records** are what people read: for every audit, whatever its verdict, a Markdown
page and a JSON file (the trace, the state, the corrections and the events) under
``.trustchain/audits/shared/`` or ``.../private/``, each folder with an ``INDEX.md``.
They are rendered from the database, so they can always be rebuilt; the database and
its hash-chained log are the record of truth.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from core.contracts import (
    AuditEvent,
    AuditTrace,
    Correction,
    HumanDecision,
    OutcomeNote,
    PolicyStatus,
    Superseded,
    ToolCallEvent,
    ToolCallStage,
    VerdictCode,
    Visibility,
    VisibilityChange,
)


class Status(StrEnum):
    APPROVED = "approved"
    PENDING = "pending"
    REJECTED = "rejected"
    BLOCKED = "blocked"
    SUPERSEDED = "superseded"


@dataclass(frozen=True)
class AuditState:
    trace: AuditTrace
    events: tuple[AuditEvent, ...]
    status: Status
    decided_by: str | None
    """'auto' for ALLOW, else who answered (and through which channel); None if nobody."""
    visibility: Visibility
    visibility_reasons: tuple[str, ...]
    superseded_by: str | None
    outcomes: tuple[OutcomeNote, ...] = field(default=())

    @property
    def audit_id(self) -> str:
        return self.trace.trace_id

    @property
    def title(self) -> str:
        return str(self.trace.proposal.context.get("title") or self.trace.proposal.task.description)

    @property
    def revises(self) -> str | None:
        value = self.trace.proposal.context.get("revises")
        return str(value) if value else None

    @property
    def origin(self) -> str:
        return str(self.trace.proposal.context.get("origin") or "declared")

    @property
    def calls(self) -> tuple[ToolCallEvent, ...]:
        """What became of the tool call this audit gated, in order (ADR-065)."""
        return tuple(e.body for e in self.events if isinstance(e.body, ToolCallEvent))

    @property
    def ran(self) -> bool:
        """Whether a tool call ran on this audit's approval (an approval is used once)."""
        return any(c.stage in (ToolCallStage.RAN, ToolCallStage.FAILED) for c in self.calls)


def fold(trace: AuditTrace, events: Sequence[AuditEvent]) -> AuditState:
    code = trace.verdict.code
    status = {VerdictCode.ALLOW: Status.APPROVED, VerdictCode.BLOCK: Status.BLOCKED}.get(
        code, Status.PENDING
    )
    decided_by = "auto" if code is VerdictCode.ALLOW else None
    visibility, reasons = Visibility.PRIVATE, ("no visibility was recorded",)
    superseded_by: str | None = None
    outcomes: list[OutcomeNote] = []
    for ev in events:
        body = ev.body
        if isinstance(body, HumanDecision):
            if status is Status.PENDING:
                status = Status.APPROVED if body.choice.value == "approve" else Status.REJECTED
                decided_by = f"{body.actor} via {body.channel.value}"
        elif isinstance(body, Superseded):
            superseded_by = body.by_trace_id
            if status in (Status.PENDING, Status.BLOCKED, Status.REJECTED):
                status = Status.SUPERSEDED
        elif isinstance(body, VisibilityChange):
            visibility, reasons = body.visibility, body.reasons
        elif isinstance(body, OutcomeNote):
            outcomes.append(body)
    return AuditState(
        trace, tuple(events), status, decided_by, visibility, tuple(reasons), superseded_by,
        tuple(outcomes),
    )  # fmt: skip


# ---------------------------------------------------------------------- rendering

Label = Callable[[str], str | None]

_SEVERITY = {"must_fix": "must fix", "should_fix": "should fix", "consider": "consider"}


def _cell(text: object, limit: int = 300) -> str:
    s = " ".join(str(text).split()).replace("|", "\\|")
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _when(trace: AuditTrace) -> str:
    return trace.proposal.submitted_at.strftime("%Y-%m-%d %H:%M UTC")


def record_json(state: AuditState, corrections: Sequence[Correction]) -> str:
    data = {
        "audit_id": state.audit_id,
        "status": state.status.value,
        "decided_by": state.decided_by,
        "visibility": state.visibility.value,
        "superseded_by": state.superseded_by,
        "corrections": [c.model_dump(mode="json") for c in corrections],
        "events": [e.model_dump(mode="json") for e in state.events],
        "trace": state.trace.model_dump(mode="json"),
    }
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


_ORIGIN = {
    "intercepted": "intercepted: a hook gated the agent's tool call before it ran",
    "detected": "detected afterwards: the agent made this decision without submitting it",
}

_STAGE = {
    "prompted": "the client asked the user in its permission prompt",
    "held": "refused until a person answers this audit (the client could not ask)",
    "allowed": "let through on a person's approval of this audit",
    "ran": "ran",
    "failed": "ran and failed",
    "not_run": "never ran after the permission prompt (denied or interrupted)",
}


def render_markdown(
    state: AuditState,
    corrections: Sequence[Correction],
    label: Label = lambda _i: None,
    learning: Sequence[str] = (),
) -> str:
    t = state.trace
    p = t.proposal
    ctx = p.context
    vd = t.verdict

    def name(node_id: str) -> str:
        where = label(node_id)
        return f"`{node_id}` ({where})" if where else f"`{node_id}`"

    out: list[str] = [f"# {state.title}", ""]
    out.append(
        f"- **Audit** `{state.audit_id}` · **Kind** {p.task.kind.replace('_', ' ')} · "
        f"**Submitted** {_when(t)} by `{p.agent_id}`"
    )
    out.append(
        f"- **Verdict** {vd.code.value.upper()} · **Status** {state.status.value.upper()}"
        + (f" ({state.decided_by})" if state.decided_by else "")
    )
    out.append(f"- **Visibility** {state.visibility.value} ({'; '.join(state.visibility_reasons)})")
    if state.origin in _ORIGIN:
        out.append(f"- **Origin** {_ORIGIN[state.origin]}")
        call = ctx.get("call")
        if isinstance(call, dict):
            where = f"`{call.get('call_id')}` in session `{call.get('session')}`"
            out.append(f"- **Tool call** {where}")
        found = ctx.get("detected_from") or []
        if found:
            out.append("- **Detected from** " + "; ".join(_cell(x, 200) for x in found))  # type: ignore[union-attr]
    if state.revises:
        out.append(f"- **Revises** `{state.revises}`")
    if state.superseded_by:
        out.append(f"- **Superseded by** `{state.superseded_by}`")
    out += ["", "## Decision", "", str(ctx.get("decision", "")), ""]
    out.append(
        f"**Reversibility** {ctx.get('reversibility', '?')} · **Impact** {ctx.get('impact', '?')}"
    )
    out += ["", "**Rationale (the agent's)**", "", p.rationale.text, ""]
    alternatives = ctx.get("alternatives") or []
    if alternatives:
        out.append("**Alternatives considered**")
        out += [f"- {a['option']}: not chosen because {a['why_not']}" for a in alternatives]  # type: ignore[index]
        out.append("")
    risks = ctx.get("risks") or []
    if risks:
        out.append("**Risks named**")
        out += [
            f"- {r['risk']}" + (f" (mitigation: {r['mitigation']})" if r.get("mitigation") else "")  # type: ignore[index,union-attr]
            for r in risks
        ]
        out.append("")
    if p.action is not None:
        a = p.action
        out += ["**Action**", "", f"- tool `{a.tool}`"]
        if a.command:
            out.append(f"- command `{_cell(a.command, 500)}`")
        out += [f"- path `{x}`" for x in a.paths]
        if a.content:
            out.append(f"- writes {len(a.content)} characters (not shown)")
        out.append("")

    out += ["## Verdict", ""]
    if t.summary is not None:
        out += [t.summary.text, ""]
    conf = vd.confidence
    out.append(
        f"Confidence {conf.overall:.2f} (threshold {conf.escalation_threshold:.2f}). This is "
        f"an uncalibrated heuristic score ({conf.method}), not a probability."
    )
    out += ["", "| Component | Value | Weight | Why |", "|---|---|---|---|"]
    out += [
        f"| {c.name} | {c.value:.2f} | {c.weight:g} | {_cell(c.explanation)} |"
        for c in conf.components
    ]
    out.append("")
    if vd.blockers or vd.warnings:
        out += ["| Finding | Level | Subject |", "|---|---|---|"]
        out += [f"| {b.code.value} | {b.level.value} | {b.subject or '-'} |" for b in vd.blockers]
        out += [f"| {w.code.value} | warning | {w.subject} |" for w in vd.warnings]
        out.append("")

    if corrections:
        out += ["## Corrections", ""]
        out += [
            f"- **{_SEVERITY[c.severity.value]}**: {c.instruction}"
            + (f"  \n  _Finding:_ {_cell(c.detail, 600)}" if c.detail else "")
            for c in corrections
        ]
        out.append("")

    out += ["## Claims and evidence", ""]
    verifications = {v.claim_id: v for v in t.verifications}
    if p.claims:
        out += ["| Claim | Field | Value | Result | Cites |", "|---|---|---|---|---|"]
        for c in p.claims:
            v = verifications.get(c.id)
            result = "not checked"
            if v is not None:
                result = v.status.value + (f" ({v.reason.value})" if v.reason else "")
                result += f", {v.layer.value} ({v.method})"
            cites = ", ".join(name(e) for e in c.evidence_ids) or "nothing"
            out.append(
                f"| `{c.id}` | {c.field} | {_cell(json.dumps(c.value, ensure_ascii=False), 200)} "
                f"| {result} | {_cell(cites, 400)} |"
            )
        out.append("")
    else:
        out += ["The decision makes no claims.", ""]
    if t.unresolved_refs:
        out.append("**Cited but not found:** " + ", ".join(name(r) for r in t.unresolved_refs))
        out.append("")
    for note in ctx.get("evidence_notes") or []:  # type: ignore[union-attr]
        out += [f"**Note:** {_cell(note, 600)}", ""]
    sources = {s.id: s for s in t.sources}
    out += [
        "**Evidence the auditor read**",
        "",
        "| Evidence | Source | Type | Hash |",
        "|---|---|---|---|",
    ]
    for e in t.evidence:
        s = sources.get(e.provenance.source_id)
        out.append(
            f"| {name(e.id)} | `{e.provenance.source_id}` | {s.source_type if s else '?'} "
            f"| `{e.content_hash[:19]}` |"
        )
    out.append("")
    if t.observations:
        out += ["**What the auditor read from it**", ""]
        out += [
            f"- `{o.id}` {o.field} = {_cell(json.dumps(o.value, ensure_ascii=False), 120)} "
            f"(from {', '.join(o.evidence_ids)})"
            for o in t.observations
        ]
        out.append("")

    if t.conflicts:
        out += ["## Conflicting evidence", ""]
        out += [
            f"- `{c.id}` {', '.join(c.fields)}: {_cell(c.description, 500)} "
            f"({'resolved' if c.resolved else 'unresolved'})"
            for c in t.conflicts
        ]
        out.append("")

    out += ["## Policy", "", f"Pack `{t.component_versions.policy_pack}`.", ""]
    rules = {r.id: r for r in t.policy_rules}
    if t.policy_results:
        out += ["| Rule | Status | Effect | Why |", "|---|---|---|---|"]
        for pr in t.policy_results:
            effect = pr.effect.value if pr.effect else "-"
            why = pr.explanation or (rules[pr.rule_id].description if pr.rule_id in rules else "")
            mark = "**FAIL**" if pr.status is PolicyStatus.FAIL else pr.status.value
            out.append(f"| `{pr.rule_id}` | {mark} | {effect} | {_cell(why, 400)} |")
        out.append("")

    if t.missing_info:
        out += ["## Missing information", ""]
        out += [f"- {m.description} ({m.impact.value})" for m in t.missing_info]
        out.append("")

    if t.review_findings:
        out += ["## Independent review (advisory)", ""]
        out += [
            f"- **{f.severity.value}** {f.category.value}: {_cell(f.text, 1000)} "
            f"(cites {', '.join(f.cited_ids)})"
            for f in t.review_findings
        ]
        out.append("")

    out += ["## Reasoning path", ""]
    out += [f"{s.order + 1}. **{s.kind.value}**: {_cell(s.summary, 600)}" for s in t.steps]
    out.append("")

    history = [e for e in state.events if not isinstance(e.body, VisibilityChange) or e.seq > 1]
    if history:
        out += ["## History", ""]
        for e in history:
            b = e.body
            when = e.at.strftime("%Y-%m-%d %H:%M UTC")
            if isinstance(b, HumanDecision):
                done = "approved" if b.choice.value == "approve" else "rejected"
                line = f"{done} by {b.actor} via {b.channel.value}"
                line += f": {b.note}" if b.note else ""
            elif isinstance(b, Superseded):
                line = f"superseded by the revised decision `{b.by_trace_id}`"
            elif isinstance(b, VisibilityChange):
                line = f"made {b.visibility.value} by the {b.actor.value}: {'; '.join(b.reasons)}"
            elif isinstance(b, ToolCallEvent):
                line = f"tool call `{b.call_id}`: {_STAGE[b.stage.value]}"
                line += f" ({_cell(b.detail, 300)})" if b.detail else ""
            else:
                line = f"outcome reported by the {b.reported_by.value}: {b.status.value}"
                line += f" ({b.note})" if b.note else ""
            out.append(f"- {when}: {line}")
        out.append("")

    if learning:
        out += ["## Learning", ""]
        out += [f"- {line}" for line in learning]
        out.append("")

    out += [
        "## Integrity",
        "",
        f"- Trace `{t.trace_id}`, proposal hash `{t.proposal_hash}`.",
        f"- Input fingerprint `{t.input_fingerprint}`.",
        "- The database's hash-chained log covers this audit and its events: "
        "run `trustchain verify` to check it. This page is rendered from the database.",
        "",
    ]
    return "\n".join(out)


def render_index(states: Iterable[AuditState], visibility: Visibility) -> str:
    rows = sorted(states, key=lambda s: (s.trace.proposal.submitted_at, s.audit_id), reverse=True)
    out = [
        f"# TrustChain audits ({visibility.value})",
        "",
        "Every audit of this project's agent decisions"
        + (", shared with the team." if visibility is Visibility.SHARED else ", kept local."),
        "",
        "| Audit | Title | Kind | Verdict | Status | Submitted |",
        "|---|---|---|---|---|---|",
    ]
    out += [
        f"| [{s.audit_id}]({s.audit_id}.md) | {_cell(s.title, 120)} | "
        f"{s.trace.proposal.task.kind} | {s.trace.verdict.code.value} | {s.status.value} | "
        f"{_when(s.trace)} |"
        for s in rows
    ]
    return "\n".join(out) + "\n"


def write_records(
    folder: Path,
    other: Path,
    state: AuditState,
    corrections: Sequence[Correction],
    label: Label,
    learning: Sequence[str] = (),
) -> Path:
    """Write the audit's .md and .json into ``folder`` and remove any copy in ``other``."""
    folder.mkdir(parents=True, exist_ok=True)
    md = folder / f"{state.audit_id}.md"
    md.write_text(render_markdown(state, corrections, label, learning), encoding="utf-8")
    (folder / f"{state.audit_id}.json").write_text(
        record_json(state, corrections), encoding="utf-8"
    )
    for ext in (".md", ".json"):
        (other / f"{state.audit_id}{ext}").unlink(missing_ok=True)
    return md
