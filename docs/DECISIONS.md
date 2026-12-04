# Architecture Decision Records

One short record per major decision: Context, Decision, Rejected alternatives,
Consequences. All ADRs below are **Accepted**. "Principle N" refers to the design
principles in [ARCHITECTURE.md §1](ARCHITECTURE.md#design-principles).

---

## ADR-001: Top-level packages with enforced dependency rules

**Context.** The core must stay domain-agnostic, agents must not reach auditor internals,
and nothing on the auditor side may see the simulator's ground truth.
**Decision.** Top-level packages `core/` (contracts + auditor engine), `plugins/` (policy
packs, adapters), `sdk/` (agent-side client), `api/` (FastAPI), `simulator/`, plus
`demos/`, `frontend/`, `docs/`, `tests/`. `tests/test_architecture.py` parses every
module's imports and enforces: `core` → nothing internal; `plugins` → `core`; `sdk` →
`core.contracts` only; `api` → `core`, `plugins`; `simulator` → `core.contracts`; no
auditor-side package imports `simulator`.
**Rejected.** *`src/trustchain/<pkg>` layout:* safer against name clashes, but not the
requested layout and one level deeper everywhere. *Rules written only in docs:* nothing
would stop them eroding under hackathon pressure.
**Consequences.** Generic top-level names (`core`, `api`) could clash with other installed
packages. Acceptable for an application that is never published to PyPI; revisit if it
ever is. Domain knowledge reaches the core only as data (policy packs, adapters).

## ADR-002: The auditor is independent of the agent

**Context.** A system that audits its own decisions with the same component that made
them produces a narrative, not an audit: the explanation inherits the decision's errors
and incentives (principle 1). Judges need to see *why* a decision was trusted.
**Decision.** Split the system into two parties with a hard boundary:
- The **agent** (any AI: LLM, model, rules) submits a `DecisionProposal`. It is
  untrusted input: its claims are hypotheses, its citations may be wrong, its rationale
  is just text.
- The **auditor** (`core/`) resolves the cited evidence itself from the evidence store,
  reads its own **observations** (`obs_`) from it, verifies every agent claim (`clm_`)
  against the evidence that claim cites, and evaluates policy only on observations and
  verified claims. It never asks the agent anything and never builds on unverified
  agent assertions: an observation may not derive from an agent claim.
- The agent's SDK can import only `core.contracts` (enforced by a test), so an agent can
  build proposals and read verdicts but cannot call or influence the auditor's logic.
- Who asserted something is visible in every ID (ADR-003).

**Rejected.** *Self-audit* (the deciding model also writes its audit trail): post-hoc,
unfalsifiable, and violates principle 1. *Trusting the agent's claims and checking only
policy:* an agent could cite a nonexistent document or misquote a real one, and policy
would happily pass. *An auditor that re-decides the task from scratch:* that is a second
agent, not an auditor, and it doubles the domain logic (see ADR-007).
**Consequences.** More records per decision (observations alongside claims). In return
the trace answers "did the agent tell the truth about its evidence?" separately from
"was the decision right?", and error attribution can blame the agent, a source, the
auditor or the policy (ADR-009). The same auditor can audit any agent that speaks the
contract.

## ADR-003: Typed, prefixed IDs that encode type and owner

**Context.** Steps, rationales, verdict blockers and error attributions all reference
graph nodes. Replays must give identical traces. Agent and auditor references need
different rules (ADR-006).
**Decision.** Every ID is `<prefix>_<body>`; each ID field accepts only its own prefixes,
and the JSON Schema enforces this too. Prefixes are grouped by **owner**: store (`src`,
`ev`), agent (`prop`, `clm`, `tc`), policy pack (`rule`), auditor (`obs`, `cv`, `pr`,
`cf`, `mi`, `pred`, `step`, `vd`), and records outside the graph (`trc`, `run`, `out`,
`ea`). Node IDs are unique within a trace; the global address of a node is
`(trace_id, node_id)`. The auditor mints bodies with `make_id(prefix, *parts)`: the first
16 hex characters of sha256 over the canonical JSON of the parts.
**Rejected.** *UUID4 everywhere:* replays would produce different IDs. *`{type, id}`
objects:* verbose, and they repeat what the prefix already says. *One `clm_` prefix for
both parties plus an `author` field:* the author would be a separate field to keep in
sync, and an agent could mint IDs that collide with the auditor's.
**Consequences.** Any ID is type-checked and attributed to its owner with no lookup. The
contracts check shape, not derivation, so fixtures can use readable bodies. 64-bit
bodies are far more than enough within one trace.

## ADR-004: A self-contained trace that embeds the proposal verbatim

**Context.** A claim can feed several rules and conflicts, so the structure is a DAG,
not a tree. An audit must stay checkable after rules and agents change.
**Decision.** Nodes refer to each other only by ID, and `AuditTrace.references()` is the
single definition of the graph's edges. The trace carries every node: the proposal
exactly as submitted, the resolved sources and evidence, observations, findings, a
snapshot of the policy rules as evaluated, steps and verdict. `proposal_hash` (sha256 of
the canonical proposal) and `input_fingerprint` (proposal hash plus resolved source
hashes) bind the trace to its inputs, and the trace re-checks both on load.
**Rejected.** *Nested objects* (claims containing their evidence): duplication, and
shared nodes can't be represented. *Traces pointing at proposals or rules stored
elsewhere:* the trace would stop being self-explanatory once those change.
**Consequences.** Traces are larger, which is fine for an audit record. Any edit to the
embedded proposal or sources is detected.

## ADR-005: Immutable, closed contracts

**Decision.** Every contract is `frozen=True` and `extra="forbid"`, sequences are tuples,
and timestamps must be timezone-aware.
**Rejected.** Mutable models: an audit record that can be edited in place invites
post-hoc changes (principle 1).
**Consequences.** The engine must build a trace once, from finished parts. A misspelled
field is an error instead of silently disappearing. Free-form JSON fields
(`DecisionProposal.context`, tool-call `arguments`) are dicts; they are covered by the
proposal hash, so changes are still detected.

## ADR-006: Agent references may dangle; auditor references may not

**Context.** An agent can cite evidence that doesn't exist, belongs to another case, or
was never ingested. Rejecting such a proposal would hide exactly the behaviour an audit
should expose. But the auditor's own references must always be sound.
**Decision.** References *made by agent nodes* (`prop`, `clm`, `tc`) may point outside
the trace, but every such ID must be listed in `AuditTrace.unresolved_refs`, and that
list must match the dangling agent references exactly. References made by any other
node must resolve. Resolution is case-scoped: a source with a `case_id` must belong to
the proposal's case. Each unresolved reference is an approval blocker. Internal proposal
references (a claim deriving from another claim, the rationale citing an agent claim)
must resolve, or the proposal is rejected as malformed.
**Rejected.** *Rejecting proposals with any unknown reference:* it loses the finding and
lets an agent probe the store. *Silently dropping unknown references:* the trace would no
longer show what the agent actually claimed.
**Consequences.** Principle 7 is enforced strictly for the auditor's rationale and
becomes a recorded finding for the agent's. A claim whose citations all dangle is
`ungrounded`, and the contract checks that status is used exactly then.

## ADR-007: The verdict gates the proposal; blockers are recomputed, not narrated

**Context.** Principles 3 and 4: hard policy is never overridden, and the system abstains
when unsure. The auditor must not become a second decision-maker (ADR-002).
**Decision.** Blockers (policy deny/escalate, unresolved conflict, blocking missing
info, contradicted claim, unresolved reference, low confidence) are computed from the
graph by `compute_blockers()`, and the verdict must list exactly those. The `Verdict`
contract then enforces:
APPROVE only if the agent proposed APPROVE and there are no blockers; DENY only if the
agent proposed DENY or a policy result denies; ESCALATE always allowed.
**Rejected.** *Guarding only in the engine:* a bug could emit a valid-looking unsafe
approval; with the rules in the contract, no such trace can exist. *Letting the auditor
upgrade a DENY to APPROVE:* the auditor would be deciding the task itself. *Free-text
reasons:* unverifiable; a coded blocker list can be recomputed.
**Consequences.** DENY vs ESCALATE precedence when both are allowed is left to the engine
phase. Soft-rule `flag` effects don't block; they lower confidence. A contradicted agent
claim blocks approval even when the auditor's observations would pass policy, because
the proposal's reasoning was built on a misreading.

## ADR-008: Policy rules are declarative data, evaluated only on usable claims

**Decision.** A rule is `(field, operator, operand, severity, on_fail, on_missing)` with a
fixed operator set, validated on creation (a hard rule can't merely flag, a soft rule
can't deny, numeric operators need numeric operands). Rules ship in versioned policy
packs (`plugins/policy_packs`) and are snapshotted into each trace with exactly one result
per rule. A result may cite only auditor observations or SUPPORTED agent claims; the same
holds for predictions and conflict resolutions.
**Rejected.** Python callables (can't be serialized, snapshotted or diffed); expression
strings evaluated at runtime (injection risk, hard to validate); evaluating policy on the
agent's claims as submitted (the agent could pass any rule by asserting the right value).
**Consequences.** Composite conditions need derived observations (e.g. `dti_v1`) or a
future, explicitly versioned operator. When a field is missing the rule is
`not_evaluable` and its `on_missing` effect applies (default: escalate).

## ADR-009: Outcome and ErrorAttribution are separate, append-only, and judge both parties

**Decision.** A trace is final once written. `Outcome` and `ErrorAttribution` point at it
by `trace_id` and are checked with `validate_feedback()`. An attribution records
`proposal_correctness` *and* `verdict_correctness`, and splits blame (weights sum to 1)
across causes. Each cause category belongs to a party (agent, source, auditor, policy,
unknown) and may only blame matching node kinds, e.g. `source_unreliable` → `src`/`ev`,
`agent_misreported_evidence` → `clm`/`tc`/`prop`.
**Rejected.** *Appending outcomes to the trace:* breaks immutability. *Judging only the
final verdict:* we couldn't measure what the auditor adds over the agent alone.
*Free-form blame:* not machine-checkable.
**Consequences.** Queries join on `trace_id`. A trace can collect several attributions
over time (e.g. from a better method later) without losing history. Escalations are
labelled `escalated` and judged separately.

## ADR-010: Run metadata is segregated for replay comparison

**Decision.** Non-deterministic data (run ID, wall-clock start and finish) lives only in
`trace.run`, and `replay_view()` drops it. Everything else must be identical for identical
inputs and `component_versions`.
**Rejected.** No run record at all (we couldn't tell two executions apart); timestamps
scattered through the trace (replays could never compare equal).
**Consequences.** Timestamps inside evidence (`extracted_at`) are part of the replay view,
so replays must reuse cached extractions, which matches principle 5.

## ADR-011: JSON Schema is generated from the models and drift-tested

**Decision.** The Pydantic models are the source of truth. `make schema` writes
`docs/schemas/` (draft 2020-12) for `AuditTrace`, `DecisionProposal`, `Outcome` and
`ErrorAttribution`; a test fails if the committed files differ.
**Rejected.** A hand-written schema: it would drift from the code.
**Consequences.** JSON Schema can't express cross-references or the verdict rules, so
those are Pydantic-only (ARCHITECTURE.md §8); a test documents this limit. Files are
pinned to LF (`.gitattributes`) so the drift check is OS-independent.

## ADR-012: Toolchain and quality gates

**Decision.** uv for environments with a committed `uv.lock`; ruff for lint and format
(also via pre-commit); pytest with warnings as errors; line+branch coverage with a 95%
floor; GitHub Actions on Python 3.11 and 3.13.
**Rejected.** pip + requirements.txt (no lockfile resolution); black + isort + flake8
(three tools where one does the job).
**Consequences.** The Makefile is a thin alias layer. On Windows without `make`, run the
`uv run …` lines directly.
