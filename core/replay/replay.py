"""Replay: re-run an audit from its trace and confirm the output is identical (ADR-036).

Everything an audit depends on is either in the trace or named by it:

- the proposal (embedded verbatim) and the recorded self-consistency samples;
- the case file: the trace embeds every source and evidence item the auditor resolved
  or swept, so by default the replay rebuilds the evidence store from the trace itself
  (pass the live store instead to also detect a store that changed since);
- the auditor's configuration, named in ``component_versions`` (stage versions, packs,
  priors, LLM, summarizer): the caller builds a pipeline, and the replay first checks
  that it carries exactly those versions;
- LLM answers, which must come from the cache (``replay_only_llm``), never a new call.

Two runs are identical when their ``replay_view()`` (the trace without run metadata,
ADR-010) is equal. When they differ, the report names the first stage, in pipeline
order, whose output differs, and lists the differing JSON paths.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from core.contracts import AuditTrace, StepKind
from core.engine import AuditPipeline, EvidenceStore, InMemoryEvidenceStore
from core.verification.llm import CachedLLM, CacheMode, LLMCache, LLMRequest, LLMResponse

#: How many differing JSON paths a report lists.
MAX_DIFFERENCES = 20


class ReplayStatus(StrEnum):
    IDENTICAL = "identical"  # same replay view
    DIVERGED = "diverged"  # the re-run produced a different audit
    VERSION_MISMATCH = "version_mismatch"  # the pipeline is not the one that audited
    FAILED = "failed"  # the re-run raised (e.g. an LLM answer missing from the cache)


@dataclass(frozen=True)
class ReplayReport:
    trace_id: str
    status: ReplayStatus
    replay_trace_id: str | None = None
    first_divergent_stage: str | None = None
    differences: tuple[str, ...] = ()
    version_mismatches: tuple[str, ...] = ()
    error: str | None = None

    @property
    def identical(self) -> bool:
        return self.status is ReplayStatus.IDENTICAL

    def render(self) -> str:
        lines = [f"replay of {self.trace_id}: {self.status.value.upper()}"]
        if self.replay_trace_id and self.replay_trace_id != self.trace_id:
            lines.append(f"  replayed as {self.replay_trace_id}")
        if self.first_divergent_stage:
            lines.append(f"  first divergent stage: {self.first_divergent_stage}")
        lines += [f"  version {m}" for m in self.version_mismatches]
        lines += [f"  differs at {d}" for d in self.differences]
        if self.error:
            lines.append(f"  error: {self.error}")
        return "\n".join(lines)


def trace_store(trace: AuditTrace) -> InMemoryEvidenceStore:
    """An evidence store holding exactly the records the trace embeds."""
    return InMemoryEvidenceStore(trace.sources, trace.evidence)


class _NoProvider:
    """Stands in for an LLM provider during replay: it is never allowed to answer."""

    def __init__(self, provider: str, model: str) -> None:
        self.provider = provider
        self.model = model

    def complete(self, request: LLMRequest) -> LLMResponse:  # pragma: no cover
        raise AssertionError("replay-only: CachedLLM must not reach the provider")


def replay_only_llm(provider: str, model: str, cache: LLMCache) -> CachedLLM:
    """A ``CachedLLM`` that answers only from ``cache`` (a miss raises ``LLMCacheMiss``)."""
    return CachedLLM(_NoProvider(provider, model), cache, CacheMode.REPLAY_ONLY)


#: The trace's contents in pipeline order, labelled by the stage that produced them.
_STAGE_FIELDS: tuple[tuple[str, Callable[[dict[str, Any]], Any]], ...] = (
    (
        StepKind.RESOLVE_REFERENCES.value,
        lambda v: (v["sources"], v["evidence"], v["unresolved_refs"]),
    ),
    (StepKind.OBSERVE.value, lambda v: v["observations"]),
    (StepKind.VERIFY_CLAIMS.value, lambda v: v["verifications"]),
    (StepKind.DETECT_OMISSIONS.value, lambda v: v["omissions"]),
    (StepKind.DETECT_CONFLICTS.value, lambda v: v["conflicts"]),
    (StepKind.EVALUATE_POLICY.value, lambda v: (v["policy_rules"], v["policy_results"])),
    (StepKind.CHECK_COMPLETENESS.value, lambda v: v["missing_info"]),
    (StepKind.REVIEW.value, lambda v: v.get("review_findings", [])),
    (StepKind.ASSESS_CONFIDENCE.value, lambda v: v["verdict"]["confidence"]),
    (StepKind.DECIDE.value, lambda v: v["verdict"]),
    ("steps", lambda v: v["steps"]),
    ("summary", lambda v: v["summary"]),
)


def first_divergent_stage(a: dict[str, Any], b: dict[str, Any]) -> str:
    for stage, part in _STAGE_FIELDS:
        if part(a) != part(b):
            return stage
    return "trace"  # only identifiers or input bindings differ


def json_differences(a: Any, b: Any, path: str = "$", limit: int = MAX_DIFFERENCES) -> list[str]:
    """JSON paths where ``a`` and ``b`` differ, depth first, at most ``limit``."""
    out: list[str] = []

    def walk(x: Any, y: Any, p: str) -> None:
        if len(out) >= limit or x == y:
            return
        if isinstance(x, dict) and isinstance(y, dict):
            for k in sorted(set(x) | set(y)):
                if k not in x or k not in y:
                    out.append(
                        f"{p}.{k}: {'missing' if k not in x else 'present'} -> "
                        f"{'missing' if k not in y else 'present'}"
                    )
                else:
                    walk(x[k], y[k], f"{p}.{k}")
        elif isinstance(x, list) and isinstance(y, list) and len(x) == len(y):
            for i, (xi, yi) in enumerate(zip(x, y, strict=True)):
                walk(xi, yi, f"{p}[{i}]")
        else:
            out.append(f"{p}: {_short(x)} -> {_short(y)}")

    walk(a, b, path)
    return out


def _short(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 80 else text[:77] + "..."


def replay(
    trace: AuditTrace,
    make_pipeline: Callable[[EvidenceStore], AuditPipeline],
    *,
    store: EvidenceStore | None = None,
) -> ReplayReport:
    """Re-run the audit ``trace`` records and compare (see the module docstring)."""
    pipeline = make_pipeline(store if store is not None else trace_store(trace))
    want = trace.component_versions.model_dump(mode="json")
    have = pipeline.versions_for(trace.proposal.task.kind).model_dump(mode="json")
    mismatches = tuple(
        f"{k}: trace {want[k]!r}, pipeline {have.get(k)!r}"
        for k in sorted(want)
        if want[k] != have.get(k)
    )
    if mismatches:
        return ReplayReport(
            trace.trace_id, ReplayStatus.VERSION_MISMATCH, version_mismatches=mismatches
        )
    try:
        again = pipeline.audit(trace.proposal, consistency=trace.self_consistency).trace
    except Exception as exc:  # the report must say why, whatever the stage raised
        return ReplayReport(
            trace.trace_id, ReplayStatus.FAILED, error=f"{type(exc).__name__}: {exc}"
        )
    a, b = trace.replay_view(), again.replay_view()
    if a == b:
        return ReplayReport(trace.trace_id, ReplayStatus.IDENTICAL, replay_trace_id=again.trace_id)
    return ReplayReport(
        trace.trace_id,
        ReplayStatus.DIVERGED,
        replay_trace_id=again.trace_id,
        first_divergent_stage=first_divergent_stage(a, b),
        differences=tuple(json_differences(a, b)),
    )
