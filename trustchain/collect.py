"""The collector: a submission in, a ``DecisionProposal`` plus the auditor's own evidence
out (ADR-058).

The agent only *names* what it read. The collector re-reads every cited project file
itself and keeps excerpts it chose, so a claim is checked against the file as it is on
disk, not against text the agent pasted:

- a quoted citation becomes a ``cited.quote`` claim on the excerpt where the quote is
  (whole lines around it). If the quote is not in the file, the excerpt is the passage
  most like it, so the record shows what the file really says there, and the claim
  fails as QUOTE_NOT_FOUND;
- a citation without a quote contributes the lines the decision pack's field patterns
  match, or else the head of the file;
- a file that can't be read (missing, outside the project, binary, too large, not UTF-8)
  is cited by an evidence ID that resolves to nothing, so the audit reports it as an
  unresolved reference instead of quietly dropping it;
- web pages, command output and user statements are recorded as the agent gave them,
  under source types the decision pack marks as self-reported: they are in the record,
  but on their own they never make a claim SUPPORTED;
- except a command a hook saw run (ADR-066): its captured output is read instead of the
  agent's copy, as ``harness.command_output``, which can support a claim, unless the
  command could print text the agent wrote into it (``echo``, a heredoc, inline code).

The case file also gets the project's requirement documents and its config files
(``pyproject.toml``, ``package.json``, ``.python-version``), cited or not, so the
auditor reads the project's own facts next to the agent's claims.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
from pathlib import Path

from core.contracts import (
    Claim,
    DecisionProposal,
    IdPrefix,
    Rationale,
    Task,
    ToolCapture,
    canonical_json,
    make_id,
)
from core.contracts.common import Decision
from core.evidence import Extraction
from core.ledger import CaptureStore
from core.verification.matching import find_quote
from core.verification.pack import FieldType, VerificationPack
from plugins.adapters import JsonDocumentAdapter, TextExcerptAdapter, line_bounds, trimmed
from trustchain.commands import normalize_command, prints_literals
from trustchain.config import STATE_DIR, ProjectPolicy
from trustchain.submission import (
    CommandCitation,
    FileCitation,
    Submission,
    UserCitation,
    WebCitation,
)

MAX_FILE_BYTES = 1_000_000
MAX_EXCERPT = 4000  # Evidence.content holds at most this many characters
HEAD_CHUNK = 3500
HEAD_CHUNKS = 6
MAX_REQUIREMENT_FILES = 10
MAX_PATTERN_MATCHES = 20

CONFIG_FILES = {
    "pyproject.toml": "project.config.pyproject",
    "package.json": "project.config.package_json",
    ".python-version": "project.config.python_version",
}
DECLARATION = "agent.declaration"
SELF_REPORTED = {"web": "web.page", "command": "command.output", "user": "user.statement"}
CAPTURED_COMMAND = "harness.command_output"
SHELL_TOOLS = ("Bash", "PowerShell")
#: How old a captured command output may be and still stand in for a cited command.
CAPTURE_WINDOW = timedelta(hours=24)


@dataclass(frozen=True)
class Collected:
    proposal: DecisionProposal
    extractions: tuple[Extraction, ...]
    labels: dict[str, str]
    """Evidence and source IDs -> where they come from, for people (``path lines=3-5``)."""
    problems: tuple[str, ...]
    """Citations the auditor could not read, and why."""
    touched: tuple[str, ...]
    """Project paths the decision cites or its action touches (for confidentiality)."""
    notes: tuple[str, ...] = ()
    """What the record should say about the evidence (e.g. a pasted command output that
    is not what the hook captured)."""


@dataclass
class _Text:
    """One text source and the ranges of it to keep."""

    text: str
    source_type: str
    label: str
    uri: str | None = None
    ranges: list[tuple[int, int]] = field(default_factory=list)

    def keep(self, start: int, end: int, *, whole_lines: bool = True) -> tuple[int, int] | None:
        """Keep ``[start, end)`` (widened to whole lines if that fits an excerpt); the
        span the excerpt will have, or None if nothing printable is left."""
        lo, hi = line_bounds(self.text, start, end) if whole_lines else (start, end)
        if hi - lo > MAX_EXCERPT:
            lo, hi = start, min(end, start + MAX_EXCERPT)
        span = trimmed(self.text, lo, hi)
        if span is not None and span not in self.ranges:
            self.ranges.append(span)
        return span

    def keep_head(self) -> None:
        pos, n = 0, 0
        while pos < len(self.text) and n < HEAD_CHUNKS:
            end = min(len(self.text), pos + HEAD_CHUNK)
            if end < len(self.text):
                cut = self.text.rfind("\n", pos, end)
                end = cut + 1 if cut > pos else end
            self.keep(pos, end, whole_lines=False)
            pos, n = end, n + 1

    def keep_quote(self, quote: str) -> tuple[tuple[int, int] | None, bool]:
        """(span of the excerpt for ``quote``, whether the quote is in the text)."""
        spans = find_quote(self.text, quote)
        if spans is not None:
            start, end = spans[0][0], spans[-1][1]
            if end - start > MAX_EXCERPT:
                return None, True
            return self.keep(start, end), True
        return self._closest(quote), False

    def _closest(self, quote: str) -> tuple[int, int] | None:
        """The window of lines sharing the most words with ``quote`` (first on ties)."""
        lines = self.text.splitlines(keepends=True)
        if not lines:
            return None
        want = set(quote.lower().split())
        n = min(len(lines), quote.count("\n") + 1)
        starts = [0]
        for ln in lines:
            starts.append(starts[-1] + len(ln))
        best, best_at = -1, 0
        for i in range(len(lines) - n + 1):
            words = set("".join(lines[i : i + n]).lower().split())
            score = len(want & words)
            if score > best:
                best, best_at = score, i
        return self.keep(starts[best_at], starts[best_at + n])

    def keep_patterns(self, pack: VerificationPack) -> int:
        smap = pack.source_map(self.source_type)
        found = 0
        for rule in smap.text if smap else ():
            for m in rule.regex.finditer(self.text):
                if found >= MAX_PATTERN_MATCHES:
                    return found
                self.keep(m.start(), m.end())
                found += 1
        return found


class Collector:
    def __init__(
        self,
        root: Path,
        policy: ProjectPolicy,
        pack: VerificationPack,
        clock: Callable[[], datetime],
        captures: CaptureStore | None = None,
    ) -> None:
        self.root = root.resolve()
        self.policy = policy
        self.pack = pack
        self.clock = clock
        self.captures = captures
        self.adapter = TextExcerptAdapter()

    # ------------------------------------------------------------------ files

    def relative(self, path: str) -> tuple[str | None, str | None]:
        """(project-relative POSIX path, why it can't be read) for a cited path."""
        p = Path(path)
        try:
            full = (p if p.is_absolute() else self.root / p).resolve()
        except (OSError, RuntimeError) as exc:  # pragma: no cover - platform-specific
            return None, f"cannot be resolved ({exc.__class__.__name__})"
        if not full.is_relative_to(self.root):
            return None, "is outside the project"
        rel = full.relative_to(self.root).as_posix()
        if rel == STATE_DIR or rel.startswith(STATE_DIR + "/"):
            return rel, "is TrustChain's own state, not project evidence"
        if not full.is_file():
            return rel, "does not exist" if not full.exists() else "is not a file"
        if full.stat().st_size > MAX_FILE_BYTES:
            return rel, f"is larger than {MAX_FILE_BYTES} bytes"
        return rel, None

    def read(self, rel: str) -> tuple[str | None, str | None]:
        data = (self.root / rel).read_bytes()
        if not data.strip():
            return None, "is empty"
        if b"\x00" in data:
            return None, "is binary"
        try:
            return data.decode("utf-8"), None
        except UnicodeDecodeError:
            return None, "is not UTF-8 text"

    def source_type(self, rel: str) -> str:
        if rel in CONFIG_FILES:
            return CONFIG_FILES[rel]
        if any(fnmatchcase(rel, g) for g in self.policy.requirements):
            return "project.requirements"
        return "project.file"

    def requirement_files(self) -> list[str]:
        found: list[str] = []
        for pattern in self.policy.requirements:
            for p in sorted(self.root.glob(pattern)):
                rel, problem = self.relative(str(p))
                if rel is not None and problem is None and rel not in found:
                    found.append(rel)
        return found[:MAX_REQUIREMENT_FILES]

    # ------------------------------------------------------------------ collect

    def collect(self, sub: Submission, *, agent_id: str, agent_version: str) -> Collected:
        now = self.clock()
        digest = hashlib.sha256(
            (canonical_json(sub.model_dump(mode="json")) + now.isoformat()).encode()
        ).hexdigest()
        case = f"D-{digest[:12]}"
        files: dict[str, _Text] = {}
        pasted: list[_Text] = []
        unreadable: dict[str, str] = {}
        problems: list[str] = []
        notes: list[str] = []
        touched: list[str] = []
        captured: dict[str, _Text] = {}

        def file(path: str) -> tuple[_Text | None, str]:
            """The file's text holder, or None plus the dangling evidence ID to cite."""
            rel, problem = self.relative(path)
            key = rel or path
            if rel is not None and rel not in touched:
                touched.append(rel)
            if problem is None and rel not in files:
                text, problem = self.read(rel)  # type: ignore[arg-type]
                if text is not None:
                    files[rel] = _Text(text, self.source_type(rel), rel, uri=rel)  # type: ignore[index]
            if problem is not None or key not in files:
                ghost = make_id(IdPrefix.EVIDENCE, case, "unreadable", key)
                if ghost not in unreadable:
                    unreadable[ghost] = f"{key} ({problem})"
                    problems.append(f"{key} {problem}")
                return None, ghost
            return files[key], ""

        # what each claim cites: (holder, span or None for "the whole citation"), or a ghost
        plans: list[list[tuple[_Text | None, tuple[int, int] | None, str, str | None]]] = []
        for c in sub.claims:
            plan = []
            for cite in c.cites:
                quote = getattr(cite, "quote", None)
                if isinstance(cite, FileCitation):
                    holder, ghost = file(cite.path)
                else:
                    holder, note = self._cited(cite, now, captured)
                    if note:
                        notes.append(note)
                    ghost = ""
                    if holder is None:  # a command with neither a capture nor pasted output
                        key = f"command `{normalize_command(cite.command)[:200]}`"  # type: ignore[union-attr]
                        ghost = make_id(IdPrefix.EVIDENCE, case, "unreadable", key)
                        if ghost not in unreadable:
                            why = "was not captured when it ran, and no output was given"
                            unreadable[ghost] = f"{key} ({why})"
                            problems.append(f"{key} {why}")
                    elif holder not in pasted:
                        pasted.append(holder)
                if holder is None:
                    plan.append((None, None, ghost, quote))
                    continue
                if quote is not None:
                    span, found = holder.keep_quote(quote)
                    if span is None and found:
                        problems.append(
                            f"a quote from {holder.label} spans more than {MAX_EXCERPT} "
                            "characters; quote a shorter passage"
                        )
                        plan.append((holder, None, "", None))
                        continue
                    plan.append((holder, span, "", quote))
                else:
                    plan.append((holder, None, "", None))
            plans.append(plan)

        action_paths: list[str] = []
        if sub.action is not None:
            action_paths = list(sub.action.paths)
            for p in action_paths:
                rel, _ = self.relative(p)
                if rel is not None and rel not in touched:
                    touched.append(rel)

        # the case file: requirement documents and config files, cited or not
        configs = [r for r in CONFIG_FILES if (self.root / r).is_file()]
        for rel in [*self.requirement_files(), *configs]:
            if rel not in files:
                _, problem = self.relative(rel)
                if problem is None:
                    text, problem = self.read(rel)
                    if text is not None:
                        files[rel] = _Text(text, self.source_type(rel), rel, uri=rel)
        for holder in files.values():
            holder.keep_patterns(self.pack)
            if not holder.ranges:
                holder.keep_head()
        for holder in pasted:
            if not holder.ranges:
                holder.keep_head()

        # extract every text source once; map kept spans to evidence IDs
        extractions: list[Extraction] = []
        labels: dict[str, str] = dict(unreadable)
        span_ids: dict[tuple[int, tuple[int, int]], str] = {}
        all_ids: dict[int, list[str]] = {}
        for holder in [*files.values(), *pasted]:
            record = self.adapter.record(
                holder.text, source_type=holder.source_type, case_id=case, received_at=now,
                uri=holder.uri,
            )  # fmt: skip
            ext = self.adapter.extract(record, holder.ranges, extracted_at=now)
            extractions.append(ext)
            labels[ext.source.id] = holder.label
            for ev in ext.evidence:
                span = ev.provenance.span
                key = (id(holder), (span.start, span.end))  # type: ignore[union-attr]
                span_ids[key] = ev.id
                all_ids.setdefault(id(holder), []).append(ev.id)
                labels[ev.id] = f"{holder.label} {ev.provenance.locator}"

        declaration = JsonDocumentAdapter(DECLARATION)
        record = declaration.record(
            {
                "alternatives_count": len(sub.alternatives),
                "risks_count": len(sub.risks),
                "reversibility": sub.reversibility.value,
                "impact": sub.impact.value,
                "origin": sub.origin.value,
            },
            case_id=case,
            received_at=now,
            issuer=agent_id,
        )
        ext = declaration.extract(record, extracted_at=now)
        extractions.append(ext)
        labels[ext.source.id] = "the submission's declaration"
        for ev in ext.evidence:
            labels[ev.id] = f"the submission's declaration {ev.provenance.locator}"

        claims, context_claims, refs = self._claims(sub, plans, span_ids, all_ids)
        proposal = DecisionProposal(
            id=make_id(IdPrefix.PROPOSAL, case),
            agent_id=agent_id,
            agent_version=agent_version,
            task=Task(kind=sub.kind.value, case_id=case, description=sub.title),
            proposed_decision=Decision.APPROVE,
            claims=tuple(claims),
            evidence_refs=tuple(refs),
            action=sub.action.to_action(str(self.root)) if sub.action is not None else None,
            rationale=Rationale(text=sub.rationale),
            context={
                "title": sub.title,
                "decision": sub.decision,
                "alternatives": [a.model_dump(mode="json") for a in sub.alternatives],
                "risks": [r.model_dump(mode="json", exclude_none=True) for r in sub.risks],
                "reversibility": sub.reversibility.value,
                "impact": sub.impact.value,
                "claims": context_claims,
                "origin": sub.origin.value,
                **({"call": sub.call.model_dump(mode="json")} if sub.call else {}),
                **({"detected_from": list(sub.detected_from)} if sub.detected_from else {}),
                **({"evidence_notes": list(notes)} if notes else {}),
                **({"unreadable_citations": dict(unreadable)} if unreadable else {}),
                **({"revises": sub.revises} if sub.revises else {}),
                **({"confidential": True} if sub.confidential else {}),
            },
            submitted_at=now,
        )
        return Collected(
            proposal, tuple(extractions), labels, tuple(problems), tuple(touched), tuple(notes)
        )

    def capture_of(self, command: str, now: datetime) -> ToolCapture | None:
        """The latest captured run of ``command`` within ``CAPTURE_WINDOW``, if any."""
        if self.captures is None:
            return None
        return self.captures.latest(
            SHELL_TOOLS, normalize_command(command), since=now - CAPTURE_WINDOW
        )

    def _cited(
        self,
        cite: WebCitation | CommandCitation | UserCitation,
        now: datetime,
        captured: dict[str, _Text],
    ) -> tuple[_Text | None, str | None]:
        """The text a non-file citation contributes, and a note for the record."""
        if isinstance(cite, WebCitation):
            return _Text(cite.content, SELF_REPORTED["web"], f"web page {cite.url}",
                         uri=cite.url), None  # fmt: skip
        if isinstance(cite, UserCitation):
            return _Text(cite.said, SELF_REPORTED["user"], "the user's words (as reported)"), None
        shown = f"`{cite.command[:80]}`"
        cap = self.capture_of(cite.command, now)
        if cap is not None and cap.output:
            if cap.id in captured:
                return captured[cap.id], None
            literal = prints_literals(cite.command)
            when = cap.observed_at.strftime("%Y-%m-%d %H:%M:%S UTC")
            holder = _Text(
                cap.output,
                SELF_REPORTED["command"] if literal else CAPTURED_COMMAND,
                f"output of {shown}, captured by the {cap.observer} hook at {when}"
                + (" (truncated)" if cap.truncated else ""),
                uri=f"capture:{cap.id}",
            )
            captured[cap.id] = holder
            note = None
            if literal:
                note = (
                    f"{shown} can print text written into the command itself (echo, a "
                    "heredoc, inline code), so its captured output counts as self-reported"
                )
            elif cite.output is not None and cite.output.strip() not in cap.output:
                note = (
                    f"the output the agent gave for {shown} is not what the hook captured; "
                    "the captured output was used"
                )
            return holder, note
        if cite.output is None:
            return None, None
        return _Text(cite.output, SELF_REPORTED["command"], f"output of {shown}"), None

    def _claims(
        self,
        sub: Submission,
        plans: list[list[tuple[_Text | None, tuple[int, int] | None, str, str | None]]],
        span_ids: dict[tuple[int, tuple[int, int]], str],
        all_ids: dict[int, list[str]],
    ) -> tuple[list[Claim], list[dict[str, object]], list[str]]:
        claims: list[Claim] = []
        context: list[dict[str, object]] = []
        refs: list[str] = []

        def ref(ids: Iterable[str]) -> tuple[str, ...]:
            out = tuple(dict.fromkeys(ids))
            refs.extend(i for i in out if i not in refs)
            return out

        for i, (c, plan) in enumerate(zip(sub.claims, plans, strict=True), start=1):
            made: list[str] = []
            cited: list[str] = []
            for j, (holder, span, ghost, quote) in enumerate(plan, start=1):
                if holder is None:
                    ids: list[str] = [ghost]
                elif span is not None:
                    ids = [span_ids[(id(holder), span)]]
                else:
                    ids = all_ids.get(id(holder), [])
                cited += ids
                if quote is not None and ids:
                    cid = f"clm_{i}q{j}"
                    claims.append(Claim(id=cid, field="cited.quote", value=quote,
                                        evidence_ids=ref(ids)))  # fmt: skip
                    made.append(cid)
            spec = self.pack.field(c.field) if c.field else None
            if (
                c.field is not None
                and spec is not None
                and spec.type not in (FieldType.QUOTE, FieldType.TEXT)
            ):
                cid = f"clm_{i}f"
                claims.append(Claim(id=cid, field=c.field, value=c.value, evidence_ids=ref(cited)))
                made.append(cid)
            if not made:
                cid = f"clm_{i}s"
                claims.append(Claim(id=cid, field="claim.statement", value=c.statement,
                                    evidence_ids=ref(cited)))  # fmt: skip
                made.append(cid)
            entry: dict[str, object] = {"statement": c.statement, "claim_ids": made}
            if c.field is not None and (
                spec is None or spec.type in (FieldType.QUOTE, FieldType.TEXT)
            ):
                entry["note"] = f"field {c.field} is not a checkable field of the decision pack"
            context.append(entry)
        return claims, context, refs
