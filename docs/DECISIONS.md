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
UNSUPPORTED with reason `no_resolvable_citation` (ADR-019), and the contract checks that
reason is used exactly then.

## ADR-007: The verdict gates the proposal; blockers are recomputed, not narrated

**Context.** Principles 3 and 4: hard policy is never overridden, and the system abstains
when unsure. The auditor must not become a second decision-maker (ADR-002).
**Decision.** Blockers (policy deny/escalate, unresolved conflict, an agent claim
outweighed in a resolved conflict (ADR-026), blocking missing info, contradicted claim,
material omission, unresolved reference, low confidence) are computed from the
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
**Update (Phase 6).** The APPROVE / DENY / ESCALATE rule above is replaced by the gate
codes of ADR-032 (ALLOW, ALLOW_WITH_WARNINGS, ESCALATE_TO_HUMAN, BLOCK); recomputed,
never narrated, blockers remain.

## ADR-008: Policy rules are declarative data, evaluated only on usable claims

**Decision.** A rule is `(field, operator, operand, severity, on_fail, on_missing)` with a
fixed operator set (Phase 4 generalised this into five rule kinds, ADR-025), validated on creation (a hard rule can't merely flag, a soft rule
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

## ADR-013: The auditor is a staged pipeline with one stage interface

**Context.** The audit has a fixed logical order: resolve references, verify claims,
look for conflicts, evaluate policy, find missing information, assess confidence,
decide, build the trace. Each step will be replaced by a real engine in later phases.
The trace must record what was computed, not a story about it (principle 1).
**Decision.** `core/engine/` runs an ordered list of stages behind one interface:
`run(AuditContext) -> StageOutput` (new artifacts, the nodes consumed, a one-line
summary). The `AuditContext` is immutable; the pipeline merges each output into a new
context. The **pipeline**, not the stage, writes each `AuditStep`, taking its outputs
from the artifacts the stage actually returned. The pipeline rejects, when it is built,
a stage list that breaks `StepKind` order, lets two stages write the same slot, or
doesn't end with the trace assembler. At run time it rejects a stage that returns a slot
it didn't declare. Conflicts run before policy so that a resolved conflict can choose
the value policy is evaluated on. Blockers come from one shared function,
`compute_blockers()`, which the decide stage and `AuditTrace` both call. In Phase 1
every stage except reference resolution was a stub that said so in its step summary;
Phase 3 replaced claim verification and added the observe and omission stages
(ADR-021, ADR-023); Phase 4 replaced conflicts, policy and missing information
(ADR-028); Phase 5 replaced confidence (ADR-031). Until then the stub confidence was
0.0, so no verdict could be APPROVE.
**Rejected.** *A single `audit()` function:* no seams to replace or test one step, and
the steps in the trace would be hand-written narration. *A mutable shared blackboard:*
a stage could overwrite an earlier finding, and outputs couldn't be attributed to a
step. *An event bus or plugin hooks:* the order is fixed by meaning, so dynamic dispatch
only adds indirection. *A placeholder confidence of 1.0 in the skeleton:* it would
approve unaudited proposals and present an invented number as a probability.
**Consequences.** "Every finding is produced by exactly one step" holds by construction.
Each stage declares a name and version; these feed `ComponentVersions` (the `auditor`
version carries a fingerprint of all stage versions), so replays detect any stage
change. A stage that produces an inconsistent artifact makes the audit fail when the
trace is built, instead of emitting an invalid trace.

## ADR-014: SDK transports, and AuditedDecision as the shared result

**Context.** Python agents should be wrapped with a decorator; other agents call REST.
The SDK may import only `core.contracts` (ADR-001), so it can't call the engine.
**Decision.** `@audited(auditor)` wraps a synchronous agent function that returns a
`DecisionProposal`, sends the proposal to an `Auditor` (anything with
`audit(proposal) -> AuditedDecision`), and returns the result. There are two
transports: `InProcessAuditor` wraps a callable the *integrator* injects (e.g.
`AuditPipeline.audit`); `HttpAuditor` POSTs to `/audit`. The decorator checks that the
returned trace's `proposal_hash` matches what it sent. `AuditedDecision` is a contract
(`trace_id`, `decision`, `trace`; the top-level fields must match the trace), so REST
and SDK return the same JSON-Schema'd type. Parsing it on the client re-runs every trace
integrity check. `POST /audit` returns 200 for every verdict, 422 for a malformed
proposal, and a bare 500 if the audit itself fails.
**Rejected.** *A REST-only SDK:* every Python integration and test would need a running
server. *Letting the SDK import the engine:* it breaks ADR-001; the agent side would
see auditor internals. *Defining `AuditedDecision` in `sdk/`:* `api/` would then depend
on `sdk/`.
**Consequences.** The same decorated agent runs in-process or remotely by swapping the
transport. The SDK uses `httpx2`, which Starlette's `TestClient` also uses, so tests
inject a `TestClient` as the HTTP client. `opentelemetry-api` is capped below 1.46
because FastAPI 0.165 still calls the `opentelemetry._logs` API that 1.46 deprecated and
changed; lift the cap when FastAPI catches up. Async agent functions are not supported
yet.

## ADR-015: Evidence adapters produce re-readable provenance; the store keeps raw content

**Context.** Phase 2 must turn documents, tool outputs, DB rows and API responses into
normalised Evidence with provenance (source ID, timestamp, content hash, extraction
method, span), and any claim must trace back to *raw* evidence. Before this phase,
`Provenance` had only a free-text `locator`, and sources kept a hash but not their content,
so a lineage could end only at "a document with this hash".
**Decision.**
- `Provenance` gains an optional, structured `span`: `CharSpan` (character offsets into a
  `text/plain` source) or `JsonPointerSpan` (an RFC 6901 pointer into an
  `application/json` source, whose excerpt is the canonical JSON of the value). Optional so
  hand-made records stay valid; adapters always set it.
- The core (`core/evidence/`) defines the `EvidenceAdapter` protocol
  (`extract(RawRecord, *, extracted_at) -> Extraction`), `make_extraction()` and the
  consistency rule `extraction_errors()`: the raw text hashes to `Source.content_hash`, and
  every span re-reads to exactly its excerpt. The four format adapters live in
  `plugins/adapters/` (text document, tool output, DB row, API response). They know
  formats, not domains.
- IDs are content-derived: `src = make_id(case, source_type, raw hash)`,
  `ev = make_id(src, span, extractor, extractor version)`. `extracted_at` is injected, so a
  replay reproduces the same records. An adapter's configuration (e.g. text patterns) is
  part of its version.
- Both stores (`InMemoryEvidenceStore`, `SqlEvidenceStore`) keep raw content keyed by
  hash and **re-check every extraction on ingest**. They do not trust the `Extraction`
  object they are handed. Ingest is all-or-nothing. A hand-added excerpt with a span is
  re-read if the raw content is known.
- API responses are stored as an envelope `{request, status, body}`, so the status code is
  evidence too. Adapters never make network calls.

**Rejected.** *Encoding the span in `locator`* ("chars=120-138"): machines can't check it,
and the locator is meant for humans. *Storing only hashes and URIs:* lineage could not
re-read the excerpt, so "trace to raw evidence" would be a pointer, not a check.
*Canonicalising every raw payload:* the stored raw would no longer be what was received.
Only `RawRecord.from_json` (for Python values) canonicalises.
**Consequences.** Raw content is UTF-8 text only; PDFs and other binary sources need an
extraction step that yields text first (deferred, as is LLM extraction). The JSON Schemas
gained the span types (regenerated; drift-tested).

## ADR-016: Source reliability is a Beta prior per source type, declared as data

**Context.** The brief asks for a source registry with Beta reliability priors. A single
`Source` record (one paystub) never recurs, so a Beta per document could never be
updated by outcomes.
**Decision.** `SourceRegistry` holds one `BetaPrior(alpha, beta)` per `source_type`,
loaded from YAML per domain (`plugins/source_priors/*.yaml`). The YAML is strict: duplicate
keys, unknown keys and non-positive parameters are errors. An undeclared type falls back
to `Beta(1, 1)`, and the lookup reports `is_default=True`, so a missing prior is never
shown as a considered one. The registry is versioned by content hash (`priors@<hex>`), and
snapshots are stored append-only in SQLite. A stored snapshot that no longer hashes to its
version is refused.
**Rejected.** *Per `issuer`, or per (type, issuer):* sparser data and more entries for a
gain we can't measure yet. Revisit once outcomes exist. *Priors in Python code:* domain
data would leak into code, and the registry couldn't be diffed or versioned.
**Consequences.** The priors are hand-set assumptions. Everything that prints them says
"not calibrated" (principle 7). Updating them from outcomes is the feedback phase's job,
and it will publish new versions, never edit old ones.

## ADR-017: The evidence graph is a two-level projection of the trace; stance comes only from auditor findings

**Context.** The brief names node types Evidence, Claim, Policy, Verdict and Outcome, and
edges supports, contradicts, derived_from and constrained_by. The trace already has finer
node kinds and relations (`AuditTrace.references()`, ADR-004), which explain the verdict.
**Decision.** `build_graph(trace, outcomes)` makes a NetworkX `MultiDiGraph`:
- Every trace node becomes a graph node with its fine `kind` (ID prefix), a coarse
  `node_type` (the brief's five plus Proposal, Finding, Step), an `owner` and its JSON
  payload. Agent references that did not resolve become placeholder nodes
  (`resolved=False`).
- Every edge of `references()` becomes a graph edge with its fine `relation` and a coarse
  `edge_type`: `derived_from`, `constrained_by`, `cites` (agent citations), or
  `structural`. `references()` stays the single definition of the trace's edges.
- The builder then *interprets auditor findings* into `supports` / `contradicts` /
  `constrained_by` edges, each with `via` = the finding it came from:
  - a SUPPORTED or CONTRADICTED verification links the evidence its decision rests on to
    the claim: the evidence its quotes come from, or the evidence behind its observations
    (through derived observations); not every excerpt it checked;
  - an observation is supported by the evidence it was read from;
  - in a conflict, the evidence behind each member (following derivations) contradicts
    every member that disagrees with it (for a value mismatch, every member with a
    different value);
  - each policy result constrains its claims and the verdict by its rule.
- An agent citation is never `supports` (principle 1). Queries return evidence *for*,
  *against*, and *cited, unverified*. Lineage walks claim → input claims → evidence →
  source → raw content and re-reads every span.
- Outcomes attach as `out --outcome_of--> vd` after `validate_feedback()`.

**Rejected.** *Only the brief's five node types and four edge types:* lossy, since steps,
blockers, missing info and tool calls would be lost and the graph could no longer explain
the verdict. *Treating citations as support:* the agent would grade itself. *`DiGraph`:*
two nodes can be linked by several relations (e.g. cites + blocked_by), so a
`MultiDiGraph` keyed by `(relation, via)` is needed.
**Consequences.** An UNSUPPORTED claim gets no stance edge, whatever it cites; tests pin
that a live audit's stance edges come only from verified claims. The coarse vocabulary is a lookup table (`core/graph/model.py`),
so adding a node kind means adding one row.

## ADR-018: SQLite via SQLAlchemy Core; the trace JSON is the truth, graph tables are an index

**Context.** The graph must persist to SQLite, and stay queryable without becoming a second
source of truth that can drift from the trace.
**Decision.** One SQLite database (`core/storage/`) holds the evidence store (raw
contents, sources, evidence), the prior snapshots, and the graph. `GraphRepository.save()`
writes, in one transaction, the trace JSON and the `graph_nodes` / `graph_edges` rows
produced by `build_graph`. `load_trace()` re-validates the JSON (every integrity check,
including input hashes), so an edited row is detected. `load_graph()` reads the index.
`verify_index()` rebuilds the graph from the trace and compares. Saving a replay (same
`replay_view()`, ADR-010) is a no-op that keeps the first run; a different audit under the
same trace ID is refused. Outcomes are appended, never written into the trace. Records are
stored as their JSON; timestamps stay ISO strings inside it. The schema is Core `Table`s,
and in-memory databases share one connection.
**Rejected.** *The SQLAlchemy ORM:* it would duplicate the frozen Pydantic contracts as
mutable mapped classes. *A pickled or GraphML graph blob:* not queryable, and unpickling is
unsafe. *Graph tables as the only record:* they could not be re-validated against the
trace's integrity rules.
**Consequences.** Graphs are stored per trace (global address `(trace_id, node_id)`,
ADR-003), so a source used by two audits appears in both. Queries across traces are
deferred. SQLite only, by design for a single-node demo; `make_engine` refuses other URLs.

## ADR-019: Three verification statuses, each UNSUPPORTED with a coded reason

**Context.** Phase 0 had five statuses (supported, contradicted, insufficient,
ungrounded, not checked), mixing *what the evidence says* with *why the auditor could not
tell*. The brief asks for SUPPORTED / CONTRADICTED / UNSUPPORTED.
**Decision.** `VerificationStatus` has exactly those three. Every UNSUPPORTED result
carries an `UnsupportedReason`: `no_resolvable_citation`, `citation_silent`,
`citation_other_field`, `ambiguous_excerpt`, `unparseable`, `derivation_unknown`,
`derivation_input_unsupported`, `derivation_not_recomputable`, `llm_abstained`,
`llm_citation_invalid`, `llm_malformed_response`. A `ClaimVerification` also records its
`layer` (deterministic or llm), `method`, `method_version` and `citations` (exact
`EvidenceQuote` spans). The contract enforces: a reason iff UNSUPPORTED; a decisive status
rests on observations or quotes; an LLM result has quotes, no observations, and only LLM
reasons; quotes come only from evidence the verification checked. `AuditTrace` re-reads
every quote against the evidence content, so a trace with a fabricated span cannot be
built or loaded.
**Rejected.** *Keeping five statuses:* the brief's three are what users act on; the
reason keeps the detail without new statuses. *Free-text reasons:* not countable, so the
eval could not break results down.
**Consequences.** UNSUPPORTED alone does not block approval (a claim nobody needs may be
weak); contradictions and omissions do. Confidence (a later phase) can weigh reasons.

## ADR-020: Verification packs: domain knowledge as validated YAML

**Context.** Checking "412.50 EUR" against a receipt needs to know which line holds the
total, its unit and its tolerance. That is domain knowledge, and the core must hold none.
**Decision.** A pack (`plugins/verification_packs/*.yaml`, loaded by
`core/verification/pack.py`) declares, for some task kinds: field types (number, date,
entity, boolean, string, text) with unit, tolerance, aliases, boolean vocabulary and
materiality; a field map per source type (JSON pointer or text regex with a `value`
group); and declarative derivations (product, quotient, sum, difference, rounding). The
loader rejects duplicate keys, unknown keys and operators, undeclared fields, options
that do not fit a field's type, and derivation cycles. A pack is versioned by content
hash, and the trace records it in `ComponentVersions.verification_pack`. Text rules match
the *label* (`^Total:`) and capture the rest; reading the value is the matcher's job,
so an unreadable total is UNPARSEABLE instead of silently unmapped.
**Rejected.** *Python plugins per domain:* code can hide anything; data can be checked
and diffed. *Learning the field map:* no data to learn from, and an auditor must be
explainable. *Expressions (`a * b`) in derivations:* an evaluator is attack surface; four
operators cover the cases.
**Consequences.** Two packs ship (expense, loan). A task kind without a pack still gets
the claim-guided parse and Layer 2, and the step summaries say what was unavailable.

## ADR-021: Layered verification; the auditor's observations vs citations

**Context.** The verifier must not grade the agent by the agent's own labels (ADR-002):
if the agent says "this excerpt is the total", that label proves nothing.
**Decision.** A new `observe` stage reads the auditor's *own* observations (`obs_`
claims) from the whole case file through the field map, and recomputes pack derivations
from them. The `verify_claims` stage then checks each claim against the evidence it
cites, first decisive answer wins: (1) no resolvable citation; (2) derived claims, whose
inputs must be SUPPORTED and whose value is compared with the auditor's derived
observation; (3) field-map observations of the claim's field in the cited evidence, where
any contradiction beats any agreement, and an excerpt mapped only to another field is
`citation_other_field`; (4) a claim-guided parse of unmapped excerpts, recorded as quotes,
never as observations, because the field label came from the agent; (5) Layer 2 for
entities, strings, booleans and text still open; (6) UNSUPPORTED with the most specific
reason. Numbers must match units exactly (no FX is assumed); dates and numbers in
ambiguous formats (`03/04/2026`, `1.234,50`) are never guessed.
**Rejected.** *Checking claims against all case evidence:* that is conflict detection, a
separate finding with its own resolution rules. *Majority vote across citations:* a
citation that disagrees must not be outvoted. *Letting the LLM see everything:* it would
be the only gate for numbers that code can check exactly.
**Consequences.** Most claims are decided deterministically. A lone unrelated number in
an unmapped excerpt reads as a contradiction (a known weakness, pinned by a test). The
logic lives in `core/verification/`, and the thin stages in `core/engine/stages/`, so
`core.verification` never imports the engine.

## ADR-022: The LLM layer: provider interface, cache, MockLLM, validated citations

**Context.** Free text ("Team offsite in Hamburg" vs "Quarterly team offsite, Hamburg")
needs a model. Models make things up, answers vary between runs, and no API key was
available when this was built.
**Decision.** `LLMProvider` is a protocol in the core; `plugins/llm/anthropic.py` is one
implementation (optional `[llm]` extra, imported lazily, SDK credentials). Every call goes
through `CachedLLM`, keyed by provider, model and the full request (prompt version
included), stored in SQLite (`llm_cache`); `replay_only` mode refuses to call out. The
entailment verifier (`entailment_v1`) sends the claim and only its cited excerpts, marked
as untrusted data, and asks for JSON with a status and verbatim quotes. The validator
locates each quote itself; an unknown or uncited evidence ID, a non-verbatim quote, or a
decisive answer without a quote discards the whole answer (`llm_citation_invalid`). A
refusal or truncated answer becomes `llm_malformed_response`. The LLM runs only on claims
the deterministic layer left open, so it can never override it. `MockLLM` abstains by
default. The provider sends no `temperature`, because current models reject sampling
parameters; replay rests on the cache, and the request still records temperature 0.
**Rejected.** *Trusting model offsets:* models miscount; locating the quote is exact.
*Repairing bad citations:* a repaired answer is no longer the model's. *Server-side model
fallback on refusals:* the answering model is part of the cache key and the component
versions, and a silent switch would record an answer under the wrong name.
**Consequences.** Replays are exact once answers are cached. Without a key, free-text
claims are UNSUPPORTED (`llm_abstained`), honestly, and the eval says so.

## ADR-023: Omissions: material facts the agent left out, as a blocking finding

**Context.** An agent can be truthful in every claim and still mislead by silence: a
bureau default, a rejected approval, a minibar bill.
**Decision.** Packs mark fields material (`always`, or when the observed value meets a
condition). The resolver now also sweeps the whole case file (`list_evidence(case_id)`,
never shared reference data), so the auditor observes evidence the agent did not cite.
A `detect_omissions` stage, after verification, emits one `Omission` (`om_`) per material
field observed but not claimed, linked to the observations (`based_on`). Each omission is
an approval blocker (`MATERIAL_OMISSION`). Deterministic only.
**Rejected.** *An LLM scanning for "anything important":* unbounded, uncheckable, and it
would make the LLM the only gate. *A missing-info finding:* missing info is what the
auditor lacks; an omission is what the agent withheld.
**Consequences.** Recall is bounded by the pack: a material fact the pack does not know
is never flagged. Claiming the field, even wrongly, is not an omission (it is checked as
a claim instead).

## ADR-024: The claim-verification eval: labelled before coding, generated report

**Context.** The brief asks for precision and recall on a small labelled set, with limits.
**Decision.** `evals/claim_verification/cases/` holds 16 cases (65 claims, two domains,
four gold omissions), written before the verifier and built through the real adapters.
Each claim has a gold status (the truth, including known-hard cases expected to fail)
and a planted category. `python -m evals.claim_verification` runs two free-text modes,
`mock` (the LLM abstains) and `baseline` (a word-overlap heuristic, labelled as a floor),
and writes `docs/reports/phase3_claim_verification.md`: confusion matrix, per-class
precision/recall/F1 with Wilson intervals, results by layer/method and by category,
omission precision/recall, every misclassified claim, and the limits. A test regenerates
the report and fails if the committed file differs. `--free-text anthropic` runs a real
model into a separate report.
**Rejected.** *Hand-written numbers in the README:* they drift. *Tuning rules until the
set passes:* the set would stop measuring anything. *Scoring reason codes:* gold labels
carry a category, not a reason; reasons are reported, not scored.
**Consequences.** The numbers are small-sample and same-author; the report says so
first. No LLM has been measured yet.

## ADR-025: Policy packs: five generic rule kinds, three outcomes, evaluated per world

**Context.** The brief asks for policy packs in YAML with generic rule types (required
evidence, numeric thresholds, forbidden actions/tools, human approval above X, source
requirements), and an evaluator that returns pass / fail / not-evaluable with evidence
references. The core must stay domain-agnostic.
**Decision.** A rule is one of five kinds, a Pydantic union discriminated on `kind`:
`threshold` (field, operator, operand, optional unit), `required_evidence` (field),
`source_requirement` (field, source types and/or a minimum number of distinct sources),
`human_approval` (field, `above`, unit; it can only ever escalate), and `forbidden`
(tools, source types and/or proposed decisions). Each rule keeps severity, `on_fail` and
`on_missing`. A pack (`plugins/policy_packs/*.yaml`) is strict YAML, its rule IDs are
namespaced `rule_<pack>.<name>`, it may set `conflicts.min_margin` (ADR-026), and it is
versioned by content hash (`loan@<hex>`). The pipeline picks a pack by `task.kind`.
Field rules read only *usable* claims (ADR-008). When those are in conflict, each rule
is evaluated in every **world**: one world without a conflict, the winning side of a
resolved conflict, one world per side of an unresolved one. Within a world it reads the
auditor's observations, and agent claims only where there is no observation. A status
counts only if it is the same in every world; otherwise the rule is NOT_EVALUABLE.
`required_evidence` is never NOT_EVALUABLE: missing evidence is exactly what it fails
on. `forbidden` rules check the decision, the tool calls the agent reports, and the
case-file sources (a forbidden tool's output found in the store counts even if the
agent didn't report the call). Every result carries the claims it read, the evidence
those claims rest on (recomputed by the trace), the subjects it judged (forbidden
rules: the proposal, tool calls, sources), and a one-line explanation.
**Rejected.** *One generic rule shape with optional fields:* every combination would be
valid, and nonsense rules would load. *Expression rules (`dti <= 0.43 and ...`):*
injection risk, unvalidated, and the trace couldn't say which value failed. *Picking a
value when sources disagree (highest reliability, first seen):* a rule would pass on a
reading the conflict detector did not choose. *Letting `human_approval` deny:* "above X
needs a person" is a routing rule, not a rejection.
**Consequences.** No unit conversion: a threshold in EUR on a USD value is
NOT_EVALUABLE, and the explanation says why. Composite conditions still need a declared
derivation (ADR-008). The decide stage is still the stub, so a DENY result escalates for
now.

## ADR-026: Conflicts are weighed by source reliability; an unclear margin stays unresolved

**Context.** The brief: detect contradicting evidence across sources, resolve it by
reliability weighting if the margin is clear, otherwise UNRESOLVED.
**Decision.** Per field, the usable claims are split into *sides* that agree under the
verification pack's comparison rules (type, unit, tolerance). Free text is never split.
Each side is weighed by its distinct *evidence bases*: a basis is a set of sources that
must all be right (one source for a read value; all of a derived value's input sources).
A side's weight is the sum of `log(r_b / (1 - r_b))` over its bases, where `r_b` is the
product of the sources' prior means (ADR-016). Shares are the softmax of the weights:
the naive-Bayes posterior under independence, exactly one true side and a uniform prior
over sides. The conflict is **resolved** iff the top share beats the runner-up by at
least the policy pack's `min_margin` (default 0.5) and by more than zero. The contract
re-checks the sides, softmax shares, ordering and resolution, so a trace can't claim a
resolution its own numbers don't support. When the readings of a derivation input
disagree, the observer derives the output once per combination of distinct readings
(never mixing two readings of one field), so the conflict reaches the derived field
(e.g. DTI) and is weighed there too. An agent claim on the losing side of a resolved
conflict raises a new blocker, **CLAIM_OUTWEIGHED**: the proposal rests on the value
the evidence rejected.
**Rejected.** *Majority vote by count:* five copies of one bad DB row would outvote a
bureau. *Highest-reliability source wins:* no notion of a margin, so 0.51 vs 0.49 would
resolve. *Re-deriving after conflict resolution:* needs a stage writing observations
after the conflict stage, which breaks single ownership of slots (ADR-013). *Letting
the LLM adjudicate:* not deterministic, and principle 1 keeps it off the gate.
**Consequences.** The shares rest on hand-set priors, so the descriptions say "not
calibrated" and the field is a *share*, not a probability. Sources are assumed
independent (a DB row typed from the paystub is not independent). A derived conflict
weighs products of reliabilities, so it can stay unresolved while its input conflict
resolves. Undeclared source types weigh zero and can never tip a vote.

## ADR-027: Missing information: required by the policy pack, ranked by blockers cleared

**Context.** The brief: a required-evidence schema from the policy pack, and a ranked
"what single item would most change the verdict", with the computation defined
explicitly.
**Decision.** The schema is the pack's field rules. A field is missing when a
`required_evidence` rule fails, a `source_requirement` rule fails (*uncorroborated*), or
any field rule is NOT_EVALUABLE for lack of a usable value. Each item is traced to its
root: a derived field is expanded to the inputs actually missing (ask for the income,
not the DTI). The reason is *absent*, *unverified* (only failed agent claims),
*disputed* (unresolved conflict) or *uncorroborated*, in that priority. A rule that is
NOT_EVALUABLE for another reason (e.g. a unit) is not missing information. The ranking:
with `B` the current finding blockers (all except LOW_CONFIDENCE, scored later),
`would_clear(i) = B ∩ clearable(i)`, where `clearable(i)` is the results of the rules
needing `i`, the unresolved conflicts on its field, and `i` itself; `unblocks(i) = B ≠ ∅
and B ⊆ would_clear(i)`. Items are sorted by: unblocks first, then most blockers
cleared, then the strongest effect among the rules needing it (deny > escalate > flag),
then the field name. The trace recomputes `would_clear`, `unblocks` and the order.
**Rejected.** *Expected value of information:* it needs calibrated outcome probabilities
we don't have (principle 7). *Re-running the audit once per hypothetical value:* the
value space is unbounded and the choice of values would be arbitrary. *Ranking by rule
order or severity alone:* doesn't say what changes the verdict.
**Consequences.** `would_clear` is optimistic: it assumes the supplied value satisfies
every rule. The ranking is the upside; the effect tie-break gives the downside. A
blocking item and its NOT_EVALUABLE rule both block, so supplying the item clears both.

## ADR-028: Phase 4 replaces the conflict, policy and missing-information stubs

**Decision.** `ConflictDetector` (`reliability_conflicts@1.0.0`), `PolicyEvaluator`
(`policy_engine@1.0.0`) and `CompletenessChecker` (`missing_info_ranker@1.0.0`) replace
the stubs; the logic lives in `core/conflicts/` and `core/policy/` and doesn't import the
engine. The pipeline takes a `PolicyRegistry` (or fixed rules, not both) and a
`SourceRegistry`; `ComponentVersions.source_priors` always names the priors in use (an
empty registry has a version too), because they change conflict resolutions.
**Consequences.** Confidence (0.0) and decide (any blocker escalates) are still stubs, so
no verdict can be APPROVE or DENY yet. The verdict vocabulary question (APPROVE/DENY vs
ALLOW/BLOCK) is still open for the decide phase.

## ADR-029: Confidence is a decomposed weighted product, recomputed by the trace, labelled uncalibrated

**Context.** The brief: a decomposed confidence (claim support, source reliability,
optional agreement, conflict penalty, completeness) with an explicit, justified
combination formula, labelled UNCALIBRATED until outcomes exist; principle 7 forbids
presenting an uncalibrated number as a probability.
**Decision.** Method `evidence_product_v1`. Components are in [0, 1], 1 meaning no doubt:
`claim_support` (deterministic SUPPORTED 1, LLM-only 0.5, else 0; no claims: 0),
`source_reliability` (mean over SUPPORTED claims of `1 - prod(1 - prod r_s)` over each
claim's independent evidence bases, `r_s` the source type's prior mean),
`agreement` (only with samples: `(k+1)/(n+1)` over distinct re-runs), `conflict`
(`prod(1 - severity * (1 - top share))`), `completeness` (`1 - sum(impact) / n`, with n
the fields the rules read plus other missing fields, blocking 1, degrading 0.5) and
`policy_flags` (share of rules not failed with FLAG, honouring ADR-008). The overall is
`prod(value ** weight)`, with per-domain exponents in the policy pack's `confidence:`
section (defaults 1, except source reliability and flags at 0.5), next to
`escalation_threshold`. The scorer is a pure function in `core/contracts/confidence.py`;
`AuditTrace` recomputes every component, ref and the overall from its own findings and
rejects an unknown method or a claim of calibration. `ConfidenceBreakdown` carries
`calibration: uncalibrated` (and `calibration_model` once calibrated).
**Rejected.** *Weighted arithmetic mean:* compensatory, so zero support can hide behind
completeness. *Normalised geometric mean:* a neutral component still dilutes the
others. *Minimum:* only one component would ever matter. *Logistic regression or a
Bayesian network:* need outcomes or invented conditional probabilities; calibration
(later) fits on top of these components. *Checking only the formula in the trace:* a
hand-edited component would pass.
**Consequences.** Neutral components are neutral, doubts compound, and each component
moves the score in its own direction (one-at-a-time tests). All constants are hand-set.
Losing a claim's support never raises the score while the source-reliability weight is
at most the claim-support weight. Confidence covers how well the proposal is grounded;
policy DENY/ESCALATE stay blockers and are not counted again. Full log:
[PHASE5_DECISIONS.md](PHASE5_DECISIONS.md).

## ADR-030: Self-consistency samples are inputs counted by the auditor, never produced by it

**Context.** Optional self-consistency: re-run the agent N times at temperature > 0 and
measure decision agreement, without the auditor grading the agent with its own help or
breaking replay.
**Decision.** The integration re-runs the agent (`@audited(auditor, samples=N)` calls the
agent function N more times with the same arguments) and submits the re-runs with the
proposal: `AuditPipeline.audit(proposal, samples)` or `POST /audit/sampled` with an
`AuditRequest`. Samples must come from the same agent and version on the same task, or
the request is refused (`SampleMismatchError`, HTTP 422). The trace records each
sample's ID, content hash and decision (`AuditTrace.self_consistency`); the hashes join
the input fingerprint (unchanged when there are none). Duplicates and copies of the
proposal count once at most.
**Rejected.** *The auditor calling the agent:* breaks independence and can't work over
REST. *An agreement rate reported by the agent:* self-grading. *Embedding whole sample
proposals in the trace:* bloat for what is a count.
**Consequences.** Agreement measures stability, not correctness, and the auditor can't
tell a genuine re-run from a fabricated one. `POST /audit` and one-argument auditor
callables are unchanged.

## ADR-031: Phase 5 replaces the confidence stub; one definition of evidence bases

**Decision.** `EvidenceConfidence` (`evidence_confidence@1.0.0`) replaces the stub and
only gathers configuration: threshold and weights from the policy pack, the reliability
of each case source type from the priors. `claim_evidence` and the new `claim_bases`
live in `core/contracts/lineage.py`; the conflict detector (ADR-026) and the confidence
scorer both use `claim_bases`, so they can't disagree about what a claim rests on. The
decide stage (still the stub rule, `stub_decider@0.2.0`) states the confidence and its
label in the rationale.
**Consequences.** Verdicts can now be APPROVE: a proposal with no blockers and confidence
at or above the threshold keeps the agent's decision. The example trace and test
builders carry recomputed breakdowns. Calibration, agent reliability and the real decide
stage are still to come.

## ADR-032: The verdict is a gate code; only a violated hard constraint blocks

**Context.** The decide stage was a stub (any blocker escalates, otherwise the agent's
decision stands) and the verdict reused the proposal's APPROVE / DENY / ESCALATE.
**Decision.** `Verdict.code` is `ALLOW`, `ALLOW_WITH_WARNINGS`, `ESCALATE_TO_HUMAN` or
`BLOCK`, ruling on whether the agent's proposed action may execute. Each blocker code has
a fixed level: only `policy_deny` blocks, and it is raised only when the proposal
violates the rule (an APPROVE against a failing hard field rule, or any failing
forbidden rule). A DENY or ESCALATE proposal that agrees with a hard rule gets the
`policy_deny_agreed` warning. A NOT_EVALUABLE blocking rule raises the new
`policy_not_evaluable` (escalate). `compute_warnings()` and `decide_verdict()` live
next to `compute_blockers()` in the contracts; the engine (`verdict_rules@1.0.0`) and
the trace both use them, and the `Verdict` refuses a code that doesn't follow from its
own blockers and warnings.
**Rejected.** *Keeping APPROVE / DENY / ESCALATE:* mixes the case outcome with the
gate. *Blocking every proposal on a hard DENY failure:* blocks correct denials.
*Blocking contradicted claims:* a contradiction may be an extraction error; a person
should look.
**Consequences.** `AuditedDecision` carries `verdict`, `proposed_decision`,
`may_execute`, `requires_human`, `blocked`; feedback judges a BLOCK as `blocked`. The
log of every call is in [PHASE6_DECISIONS.md](PHASE6_DECISIONS.md) A and B.

## ADR-033: The trace is assembled only from per-stage stored artifacts

**Context.** "The trace is a byproduct" was a convention: the assembler read the
pipeline's in-memory context.
**Decision.** The pipeline writes the audit's inputs and then every stage's output and
step to an `ArtifactStore` (in memory by default, `SqlArtifactStore` for table
`audit_artifacts`) as canonical JSON under a content hash, keeping a receipt of each
hash. The `TraceAssembler` reads the run back from the store, checks every record
against its hash and its receipt and the slot set against what was written,
re-validates each as its contract type, and builds the trace from those alone.
**Rejected.** *Assembling from the context and storing a copy:* nobody would read it.
*Storing only the finished trace:* nothing shows what each stage produced.
**Consequences.** A record changed, added or lost mid-run fails the audit
(`StageContractError`); tests drive this with a tampering store.

## ADR-034: A plain-language summary with validated citations, LLM optional

**Context.** Principle 9: any ID an LLM cites must exist in the evidence graph; a
summary for non-technical readers must not be able to misstate the verdict.
**Decision.** `AuditTrace.summary` (required in `AuditedDecision`) is written after the
verdict by a `Summarizer`. Valid means: every sentence cites a node; cited IDs are
nodes of this trace; the verdict and every blocker subject are cited; exactly the
verdict's code is named. `TemplateSummarizer` always passes and is the default.
`LLMSummarizer` keeps a model's answer only if it passes every check, otherwise it uses
the template and records `fallback_reason`; answers are never repaired. The summarizer
tag is recorded in `ComponentVersions.summarizer`.
**Rejected.** *Checking only that cited IDs exist:* the summary could omit the blocker
that matters. *Filtering bad sentences:* the auditor would become the author of the rest.
**Consequences.** Without an API key every summary is the template. The check covers
citations and the verdict code, not the truth of every sentence.

## ADR-035: An append-only, hash-chained audit log with a verify command

**Context.** Stored traces and outcomes must be tamper-evident.
**Decision.** Table `audit_log`: one entry per stored trace or outcome, written in the
same transaction, holding the hash of the record's stored bytes, the previous entry's
hash and its own hash over all fields. SQLite triggers refuse UPDATE and DELETE on the
log, traces and outcomes. `verify_log` (CLI: `python -m cli verify`) checks sequence,
links, entry hashes, payloads, coverage in both directions and re-validation, and an
optional anchor (`--expect-head`) that must still be in the chain.
**Rejected.** *A separate log file:* two stores to keep in step. *A Merkle tree:* proves
single entries to third parties, which nothing needs yet.
**Consequences.** Any edit, deletion, insertion or reordering is detected; removing the
newest entries with their records is detected only with an anchor kept elsewhere.

## ADR-036: Replay from a trace, with version checks and replay-only LLM calls

**Context.** Principle 6 needs an operational check, not only a test.
**Decision.** `replay(trace, make_pipeline)` rebuilds the evidence store from the trace
(or uses the live one), refuses a pipeline whose component versions differ
(VERSION_MISMATCH), re-runs the audit with the recorded self-consistency and LLM answers
from the cache only, and compares replay views: IDENTICAL, or DIVERGED with the first
divergent stage and the differing JSON paths, or FAILED (e.g. a cache miss).
`python -m cli replay` rebuilds the auditor from the shipped plugins by version.
**Rejected.** *Replaying from stored artifacts:* proves storage, not determinism.
**Consequences.** All Phase 5 and 6 demo audits replay identically. Settings that are not
versioned (the stage default escalation threshold) are caught as DIVERGED, not
VERSION_MISMATCH.

## ADR-037: Outcomes arrive through domain adapters and are linked to their audit

**Context.** Deliverable 5 needs outcomes in, compared with what the audit predicted,
while the core stays domain-agnostic.
**Decision.** `POST /outcome` takes an `OutcomeReport` (trace ID, adapter name, domain
payload). A plugin `OutcomeAdapter` turns it into an `Outcome` and judges whether the
*proposed* decision was right (None for an escalation). The `FeedbackRecord` keeps the
proposal, verdict, raw score, the calibrated probability of the model fitted *before*
the outcome (prequential), and the source checks: revealed facts compared with the
auditor's per-source observations using the verification pack's comparison. One outcome
per audit (409 on a second).
**Rejected.** *Clients posting a `correct` flag:* hides the judgement rule.
*Blaming the cited sources for a wrong decision:* a wrong decision is not a wrong fact.
**Consequences.** Outcomes, feedback records and ledger entries are append-only and in
the hash-chained log. Corrections to an outcome are not supported yet.

## ADR-038: Source reliability is a Beta posterior with forgetting

**Context.** Priors (ADR-016) were hand-set; a source that degrades must be caught.
**Decision.** Per source type, `Beta(alpha0 + correct, beta0 + wrong)` where the counts
are discounted by 0.98 before each check (memory ~50 checks) and kept apart from the
prior. Each update publishes a new registry snapshot; audits record the version, the
API rebuilds its pipeline with it, and replay loads stored snapshots.
**Rejected.** *Plain accumulation:* averages years of history, so degradation shows late.
*A sliding window of counts:* cliffs when old checks drop out.
**Consequences.** In the longitudinal run the degrading bureau falls from 0.975 to about
0.61 while other sources move less than 0.03. Certainty is capped at ~50 checks.

## ADR-039: Rolling-window calibration with guards and shrinkage, kept outside the trace

**Context.** Principle 7: the score may be shown as a probability only once outcomes
calibrate it, and measurably.
**Decision.** Every 10 judged outcomes, refit on the latest 300: no model below 30
points or 5 of either label; Platt (smoothed targets) below 150; isotonic from 150; then
shrink toward the base rate with weight `n / (n + 20)`. Pure Python, rounded, so a fit
is reproducible. The calibrated probability is attached to the `AuditedDecision`, not
written into the trace, and the gate still uses the raw score.
**Rejected.** *scikit-learn:* results can shift between versions, which would break
ledger recomputation. *Gating on the calibrated value now:* needs the calibrator in the
trace and a re-chosen threshold; deferred.
**Consequences.** Calibration error (ECE per 100 cases, prequential) falls from 0.11 to
0.02-0.05 in the run, and lags a drift by up to a window.

## ADR-040: A learning ledger whose entries recompute themselves

**Context.** Learning must be measurable and auditable: what changed, from what, why.
**Decision.** Each reliability update and calibration refit is a `LedgerEntry` with
before, after and the triggering outcome IDs. A reliability entry is re-derived from its
checks on load; a calibration entry is re-fitted from its stored training window and
its ECE values recomputed. Current learned state is read back from the latest entries.
**Rejected.** *A mutable "current parameters" table:* a second copy that can drift.
**Consequences.** `verify_log` re-checks every update. A calibration entry is ~20 KB.

## ADR-041: Error attribution is a Shapley game over counterfactual replays

**Context.** The brief asks why each wrong audit was wrong: BAD_EVIDENCE,
MISSING_EVIDENCE, UNRESOLVED_CONFLICT, POLICY_GAP, AGENT_REASONING_ERROR,
MISCALIBRATION or IRREDUCIBLE_NOISE, aggregated by cause and source.
**Decision.** Each candidate cause is an *intervention* on the stored audit's inputs: a
source's wrong excerpt replaced by the revealed value, a missing field supplied, an
admissible policy variant, the threshold that gates on the calibrated probability, the
reference agent. The audit is re-run from the earliest stage the change touches, for
every subset of the interventions (at most 6, so 64 replays), and each intervention's
exact Shapley value of the regret it removes is its share; what remains with all of
them applied is IRREDUCIBLE_NOISE. Regret: 1 for an executed wrong decision, 0.5 for a
needless block, 0.1 for a needless escalation (per domain), 0 for an escalation the
policy mandates. A wrong proposal gets a second game (agent re-run) or, without a
replay hook, rules read from the trace. The brief's seven causes are the categories;
a detail code says which variant of each. The record recomputes its own causes from
its coalition table.
**Rejected.** *A rule cascade* ("first check evidence, then policy..."): order-dependent
and silent on joint causes. *An LLM judge:* not independent, not replayable.
*Sampling Shapley:* unnecessary at six players.
**Consequences.** 140 planted probes are recovered (truth and production mode, top cause
accuracy 1.00; see the Phase 8 report). Up to 64 replays per audit; joint defects split
weight, which makes "the" cause less meaningful.

## ADR-042: Attribution settings apart from policy packs; variants come from the pack

**Context.** Regret costs and how policy variants are tried are domain choices, but they
never change a verdict.
**Decision.** `plugins/attribution/<domain>.yaml` holds regret costs, variant families
(relative threshold moves, guards for material fields no rule reads, on_missing and soft
rules hardened) and admissibility settings. Variants are generated from the policy and
verification packs, one rule at a time.
**Rejected.** *Costs inside the policy pack:* changing a cost would change the pack
version and with it every trace ID.
**Consequences.** A policy gap is only found among the generated one-rule variants.

## ADR-043: Two reference modes: simulator truth and the production approximation

**Context.** A simulator knows every true fact, the true probability that a decision is
right, and can re-run the agent; a deployment knows what the outcome revealed.
**Decision.** `simulator_truth` uses all true facts, *expected*-regret backtests and the
agent replay hook plus a reference agent; `production` uses revealed facts,
*realized*-regret backtests with a one-sided z test (at least 5 changed verdicts,
z >= 1.645), and reads agent errors from the trace (a proposal that breaks a hard rule
on its own evidence; a claim its own evidence contradicts). A policy variant is a
player only if admissible on the history *without* the attributed case. The calibrated
gate uses the model in force when the audit was decided (by audit-log order).
**Rejected.** *Truth only:* undeployable. *Production only:* no ground truth to test on.
**Consequences.** Production matches truth in the run because the simulated outcome
reveals every relevant fact; when it does not (the omitted prior default), the error
becomes noise. Selective labels (no outcome for denials) are not simulated.

## ADR-044: Attributions are append-only, logged, recomputing and never applied

**Context.** An attribution is evidence about the auditor; it must be auditable like the
audit itself.
**Decision.** Stored in an append-only `attributions` table and the hash-chained log;
`verify_log` re-validates each. The ID covers trace, mode, method and settings versions
and the judged-history size, so a later attribution on more outcomes is a new record
and a repeat is a no-op. Recommendations are deterministic templates over the totals;
nothing changes a policy, prior or threshold automatically.
**Rejected.** *Overwriting with the latest attribution:* loses what was concluded when.
**Consequences.** `cli attribute --verify` re-derives stored attributions made on the
current history; older ones are reported as not comparable.

## ADR-045: New domains plug in through plugins only; one pipeline, a deployment per domain

**Context.** The core must stay domain-agnostic, and Phase 9 has to show it: three more
agents in three domains (refund approval, code-change review, retrieval-augmented support
answers), each with a simulated world that hides the ground truth and reveals outcomes
late.
**Decision.** Each domain adds six plugin files in the existing per-kind directories: a
case-file adapter over the four format adapters, a verification pack, a policy pack,
source priors, an outcome adapter (registered in `default_outcome_adapters`) and
attribution settings. One `AuditPipeline`, built from every shipped pack, audits all
three task kinds; each domain is its own deployment (database, log, learning loop)
whose pipeline is the shared one with its learned reliability swapped in. Worlds, agents
and the delayed-outcome driver live in `simulator/` and `demos/`.
**Rejected.** *A `plugins/<domain>/` package per domain:* every loader globs one
directory per plugin kind. *One deployment for all domains:* the calibrator is per
deployment, so calibration would be pooled across domains. *New format adapters:* the
four existing ones covered every record.
**Consequences.** The API, CLI, replay and attribution handle the new domains unchanged.
A multi-domain deployment would need calibration keyed by task kind (not built).

## ADR-046: Outcome adapters may judge a proposal by its content

**Context.** Error attribution judged a counterfactual proposal (an agent re-run on
corrected evidence, a reference agent's) by its decision alone. For an answer sent to a
customer, "approve" (send it) is right or wrong by what the answer says, so a re-run that
fixes the answer was still scored wrong, and errors caused by bad evidence came out as
noise.
**Decision.** An optional `ContentJudge.judge_proposal(proposal, outcome)` on outcome
adapters. The engine keeps the recorded judgement for the audited proposal, uses
`judge_proposal` for any other proposal when the adapter has it, and otherwise judges by
decision exactly as before. The support adapter implements it; its `judge_decision`
returns None, since a bare "approve" says nothing.
**Rejected.** *Reframing the demo* (a yes/no question, or reusing the audited answer's
judgement): it hides the gap instead of closing it. *A mandatory protocol method:* breaks
every adapter for a need only content-bearing domains have. *Decision values that carry
content:* mixes the gate vocabulary with the action.
**Consequences.** The only core change in Phase 9 (3 files, +52/-6 lines). Adapters
without the method are unaffected; the Phase 8 report regenerates byte for byte.
