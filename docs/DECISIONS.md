# Architecture Decision Records

One short record per decision: **Context**, **Decision**, **Rejected** alternatives,
**Consequences**. "Principle N" refers to the design principles in
[ARCHITECTURE.md](ARCHITECTURE.md#design-principles).

This file was rewritten in Phase 10, when TrustChain stopped being a REST service with
demo business domains and became a plug-in auditor for AI agents (ADR-047). The records
keep their numbers, because the code cites them; each one now describes the decision as
it stands. ADR-014 and ADR-045 are retired; ADR-047 to ADR-050 record the pivot. Every design
decision is recorded here; there are no separate per-phase decision logs.

---

## ADR-001: Top-level packages with enforced dependency rules

**Context.** The core must stay domain-agnostic, and auditor logic must not depend on
how it is wired or tested.
**Decision.** Top-level packages `core/` (contracts and the auditor), `plugins/`
(adapters, LLM providers, outcome adapters), `cli/` (operator commands) and `evals/`
(labelled evaluations), plus `tests/` and `docs/`. `tests/test_architecture.py` parses
every module's imports and enforces: `core` imports nothing else in the project;
`plugins` imports `core`; `cli` imports `core` and `plugins`; `evals` imports `core` and
`plugins`. Nothing shipped imports `tests/`.
**Rejected.** *A `src/trustchain/<pkg>` layout:* one level deeper everywhere for a
project that is not published to PyPI. *Rules written only in docs:* they erode.
**Consequences.** Domain knowledge reaches the core only as data (packs, priors,
settings) loaded from a directory the caller names.

## ADR-002: The auditor is independent of the agent

**Context.** A system that audits its own decisions with the component that made them
produces a narrative, not an audit (principle 1).
**Decision.** Two parties with a hard boundary. The **agent** submits a
`DecisionProposal`: untrusted input whose claims are hypotheses and whose citations may
be wrong. The **auditor** (`core/`) resolves the cited evidence itself, reads its own
**observations** (`obs_`) from it, verifies every agent claim (`clm_`) against the
evidence that claim cites, and evaluates policy only on observations and verified
claims. It never asks the agent anything; an observation may not derive from an agent
claim. Who asserted something is visible in every ID (ADR-003).
**Rejected.** *Self-audit:* post-hoc and unfalsifiable. *Checking only policy on the
agent's claims:* an agent could cite a document that does not exist. *An auditor that
re-decides the task:* a second agent, not an auditor.
**Consequences.** More records per decision, but the trace answers "did the agent tell
the truth about its evidence?" separately from "was the decision right?".

## ADR-003: Typed, prefixed IDs that encode type and owner

**Decision.** Every ID is `<prefix>_<body>`, and each ID field accepts only its own
prefixes (also in the JSON Schema). Prefixes are grouped by owner: store (`src`, `ev`),
agent (`prop`, `clm`, `tc`), policy pack (`rule`), auditor (`obs`, `cv`, `pr`, `cf`,
`mi`, `om`, `pred`, `step`, `vd`) and records outside the graph (`trc`, `run`, `out`,
`ea`). The auditor mints bodies with `make_id(prefix, *parts)`: 16 hex characters of
sha256 over the canonical JSON of the parts.
**Rejected.** *UUID4:* replays would differ. *One `clm_` prefix plus an author field:*
an agent could mint IDs that collide with the auditor's.
**Consequences.** Any ID is type-checked and attributed to its owner without a lookup.

## ADR-004: A self-contained trace that embeds the proposal verbatim

**Decision.** Nodes refer to each other only by ID, and `AuditTrace.references()` is the
single definition of the graph's edges. The trace carries the proposal as submitted, the
resolved sources and evidence, observations, findings, a snapshot of the rules as
evaluated, steps and verdict. `proposal_hash` and `input_fingerprint` bind it to its
inputs and are re-checked on load.
**Rejected.** *Nested objects:* shared nodes can't be represented. *Pointers to
proposals or rules stored elsewhere:* the trace stops explaining itself once they change.
**Consequences.** Traces are larger; any edit to the embedded inputs is detected.

## ADR-005: Immutable, closed contracts

**Decision.** Every contract is `frozen=True` and `extra="forbid"`, sequences are tuples,
timestamps must be timezone-aware.
**Rejected.** Mutable models: an audit record that can be edited in place invites
post-hoc changes.
**Consequences.** A trace is built once, from finished parts. Free-form JSON fields
(`DecisionProposal.context`, tool-call `arguments`) are covered by the proposal hash.

## ADR-006: Agent references may dangle; auditor references may not

**Decision.** References made by agent nodes (`prop`, `clm`, `tc`) may point outside the
trace, but each must be listed in `AuditTrace.unresolved_refs`, and that list must match
exactly. Every other reference must resolve, case-scoped. Each unresolved reference
blocks approval; a claim whose citations all dangle is UNSUPPORTED
(`no_resolvable_citation`).
**Rejected.** *Rejecting such proposals:* hides the behaviour an audit should expose.
*Dropping unknown references:* the trace would no longer show what was claimed.
**Consequences.** Principle 9 holds strictly for the auditor and becomes a recorded
finding for the agent.

## ADR-007: Blockers are recomputed, not narrated

**Decision.** Blockers (policy deny or escalate, unresolved conflict, an agent claim
outweighed in a resolved conflict, blocking missing information, contradicted claim,
material omission, unresolved reference, low confidence) are computed from the graph by
`compute_blockers()`, and the verdict must list exactly those. The verdict codes are
ADR-032's.
**Rejected.** *Guarding only in the engine:* a bug could emit a valid-looking unsafe
verdict; with the rule in the contract no such trace can exist. *Free-text reasons:*
not recomputable.
**Consequences.** Soft-rule flags lower confidence instead of blocking. A contradicted
claim blocks approval even when the auditor's observations would pass policy.

## ADR-008: Policy rules are declarative data, evaluated only on usable claims

**Decision.** Rules ship in versioned policy packs (YAML), are validated on load (a hard
rule can't merely flag, a soft rule can't deny) and are snapshotted into each trace with
one result per rule. A result may cite only auditor observations or SUPPORTED agent
claims.
**Rejected.** *Python callables:* can't be snapshotted or diffed. *Expression strings:*
injection risk. *Evaluating the agent's claims as submitted:* the agent could pass any
rule by asserting the right value.
**Consequences.** Composite conditions need a declared derivation. A missing field makes
a rule `not_evaluable`, and its `on_missing` effect applies (default: escalate).

## ADR-009: Outcome and ErrorAttribution are separate, append-only, and judge both parties

**Decision.** A trace is final once written. `Outcome` and `ErrorAttribution` point at
it by `trace_id` and are checked with `validate_feedback()`. Attributions judge the
proposal and the verdict separately and split blame across causes whose party (agent,
source, auditor, policy, unknown) limits which node kinds they may blame.
**Rejected.** *Appending outcomes to the trace:* breaks immutability. *Judging only the
verdict:* hides what the auditor adds over the agent.
**Consequences.** A trace can collect several attributions over time.

## ADR-010: Run metadata is segregated for replay comparison

**Decision.** Non-deterministic data (run ID, wall-clock times) lives only in
`trace.run`, and `replay_view()` drops it.
**Consequences.** Evidence timestamps are part of the replay view, so replays reuse
recorded extractions (principle 6).

## ADR-011: JSON Schema is generated from the models and drift-tested

**Decision.** The Pydantic models are the source of truth; `make schema` writes
`docs/schemas/` (draft 2020-12), and a test fails if the committed files differ.
**Rejected.** A hand-written schema: it drifts.
**Consequences.** Cross-references and verdict rules are Pydantic-only; files are pinned
to LF so the drift check is OS-independent.

## ADR-012: Toolchain and quality gates

**Decision.** uv with a committed `uv.lock`; ruff for lint and format; pytest with
warnings as errors; line+branch coverage with a 95% floor; CI on Python 3.11 and 3.13.
**Consequences.** The Makefile is a thin alias layer; on Windows run the `uv run` lines.

## ADR-013: The auditor is a staged pipeline with one stage interface

**Decision.** `core/engine/` runs an ordered list of stages behind
`run(AuditContext) -> StageOutput`. The context is immutable; the **pipeline**, not the
stage, writes each `AuditStep` from the artifacts the stage returned. A stage list that
breaks the step order, lets two stages write one slot, or doesn't end with the trace
assembler is refused when the pipeline is built. Blockers come from one shared function
that the decide stage and the trace both call. Each stage has a name and version, which
feed `ComponentVersions`.
**Rejected.** *A single `audit()` function:* no seams, and steps would be narration. *A
mutable blackboard:* a stage could overwrite an earlier finding.
**Consequences.** Every finding is produced by exactly one step, by construction, and a
replay detects any stage change.

## ADR-014: SDK transports (retired in Phase 10)

The Python decorator SDK and the REST transport were removed with the FastAPI service
(ADR-047). `AuditedDecision` stays: it is the result every integration returns.

## ADR-015: Evidence adapters produce re-readable provenance; the store keeps raw content

**Decision.** `Provenance` carries a structured span: `CharSpan` into text or
`JsonPointerSpan` into JSON. The core defines the `EvidenceAdapter` protocol and the
consistency rule (the raw text hashes to the source's `content_hash`, and every span
re-reads to its excerpt). Four format adapters (text, tool output, DB row, API response)
live in `plugins/adapters/`; they know formats, not domains. IDs are content-derived and
`extracted_at` is injected. Both evidence stores keep raw content and **re-check every
extraction on ingest**.
**Rejected.** *Spans encoded in a free-text locator:* not checkable. *Hashes without
content:* lineage could not re-read the excerpt.
**Consequences.** Raw content is UTF-8 text; binary sources need a text extraction step
first.

## ADR-016: Source reliability is a Beta prior per source type, declared as data

**Decision.** `SourceRegistry` holds one `Beta(alpha, beta)` per `source_type`, loaded
from strict YAML. An undeclared type falls back to `Beta(1, 1)` and says so. The
registry is versioned by content hash and stored append-only.
**Rejected.** *Per document:* a document never recurs, so it could never be updated.
*Priors in code:* not diffable.
**Consequences.** Priors are hand-set and labelled not calibrated until outcomes update
them (ADR-038).

## ADR-017: The evidence graph is a two-level projection of the trace; stance comes only from auditor findings

**Decision.** `build_graph(trace, outcomes)` makes a NetworkX `MultiDiGraph`: every
trace node with a fine `kind`, a coarse `node_type` and an `owner`; every edge of
`references()` with a fine `relation` and a coarse `edge_type`. `supports` and
`contradicts` edges come only from auditor findings (verifications, observations,
conflicts), each with the finding it came from. An agent citation is never `supports`.
**Rejected.** *Only the brief's five node types:* the graph could no longer explain the
verdict. *Citations as support:* the agent would grade itself.
**Consequences.** An UNSUPPORTED claim gets no stance edge, whatever it cites.

## ADR-018: SQLite via SQLAlchemy Core; the trace JSON is the truth, graph tables are an index

**Decision.** One SQLite database holds the evidence store, prior snapshots, traces and
the graph index. `GraphRepository.save()` writes the trace JSON and its graph rows in one
transaction; `load_trace()` re-validates every integrity check. Saving a replay is a
no-op; a different audit under the same trace ID is refused.
**Rejected.** *The ORM:* duplicates the frozen contracts as mutable classes. *A pickled
graph:* not queryable and unsafe to load.
**Consequences.** SQLite only, by design for a single-user tool.

## ADR-019: Three verification statuses, each UNSUPPORTED with a coded reason

**Decision.** SUPPORTED / CONTRADICTED / UNSUPPORTED; every UNSUPPORTED result carries
an `UnsupportedReason`. A verification records its layer, method, version and exact
`EvidenceQuote` spans, and the trace re-reads every quote.
**Rejected.** *More statuses:* the reason keeps the detail. *Free-text reasons:* not
countable.
**Consequences.** UNSUPPORTED alone does not block; contradictions and omissions do.

## ADR-020: Verification packs: domain knowledge as validated YAML

**Decision.** A verification pack declares, for some task kinds: field types (number,
date, entity, boolean, string, text) with unit, tolerance, aliases and materiality; a
field map per source type (JSON pointer or text regex); and declarative derivations.
The loader rejects anything unknown or inconsistent. A pack is versioned by content
hash and recorded in the trace.
**Rejected.** *Python plugins per domain:* code can hide anything. *A learned field
map:* no data, and not explainable. *Expressions in derivations:* attack surface.
**Consequences.** A task kind without a pack still gets the claim-guided parse and the
LLM layer, and the step summaries say what was unavailable. No pack ships after Phase 10;
the decision pack arrives in Phase 11.

## ADR-021: Layered verification; the auditor's observations vs citations

**Decision.** An `observe` stage reads the auditor's own observations from the whole
case file through the field map and recomputes derivations. `verify_claims` checks each
claim against the evidence it cites, first decisive answer wins: no resolvable
citation; derived claims (inputs must be SUPPORTED); field-map observations (any
contradiction beats any agreement); a claim-guided parse of unmapped excerpts; the LLM
layer for text, entities, strings and booleans; else UNSUPPORTED with the most specific
reason. Units must match exactly, and ambiguous dates and number formats are never
guessed.
**Rejected.** *Checking claims against all case evidence:* that is conflict detection.
*Letting the LLM see everything:* it would gate numbers code can check exactly.
**Consequences.** Most claims are decided deterministically. A lone unrelated number in
an unmapped excerpt reads as a contradiction (a known weakness, pinned by a test).

## ADR-022: The LLM layer: provider interface, cache, MockLLM, validated citations

**Decision.** `LLMProvider` is a core protocol; `plugins/llm/anthropic.py` implements it
(optional `[llm]` extra). Every call goes through `CachedLLM`, keyed by the full
request; replay-only mode refuses to call out. The entailment verifier sends only the
cited excerpts, marked as untrusted, and keeps an answer only if every quote is verbatim
and every cited ID was offered; answers are never repaired. The LLM runs only on claims
the deterministic layer left open. `MockLLM` abstains by default.
**Rejected.** *Trusting model offsets:* models miscount. *Silent model fallback:* the
answer would be recorded under the wrong name.
**Consequences.** Replays are exact once answers are cached; without a key free-text
claims are UNSUPPORTED (`llm_abstained`).

## ADR-023: Omissions: material facts the agent left out, as a blocking finding

**Decision.** Packs mark fields material (always, or on a condition). The resolver
sweeps the whole case file, so the auditor observes evidence the agent did not cite; a
`detect_omissions` stage emits one `Omission` per material field observed but not
claimed, and each blocks approval.
**Rejected.** *An LLM scanning for anything important:* unbounded and uncheckable.
**Consequences.** Recall is bounded by the pack.

## ADR-024: The claim-verification eval: labelled cases, generated report

**Decision.** `python -m evals.claim_verification` audits labelled cases through the
real adapters and pipeline and renders a report: confusion matrix, per-class
precision/recall/F1 with Wilson intervals, results by layer, method and category,
omission precision/recall, every misclassified claim, and the limits. Free-text modes:
`mock` (the LLM abstains) and `baseline` (a word-overlap floor); `--free-text anthropic`
runs a real model. The cases, packs and report path are arguments (ADR-050).
**Rejected.** *Hand-written numbers:* they drift. *Tuning rules until the set passes.*
**Consequences.** Small-sample and same-author numbers; the report says so first.

## ADR-025: Policy packs: five generic rule kinds, three outcomes, evaluated per world

**Decision.** A rule is `threshold`, `required_evidence`, `source_requirement`,
`human_approval` (can only escalate) or `forbidden` (tools, source types, decisions),
each with severity, `on_fail` and `on_missing`. Packs are strict YAML, namespaced
`rule_<pack>.<name>` and versioned by content hash; the pipeline picks one by
`task.kind`. When readings conflict, each rule is evaluated in every **world** (one per
side of an unresolved conflict); a status counts only if every world agrees, else the
rule is NOT_EVALUABLE.
**Rejected.** *One rule shape with optional fields:* nonsense rules would load.
*Picking a value when sources disagree:* a rule would pass on a reading the conflict
detector did not choose.
**Consequences.** No unit conversion: a threshold in another unit is NOT_EVALUABLE.

## ADR-026: Conflicts are weighed by source reliability; an unclear margin stays unresolved

**Decision.** Per field, usable claims are split into sides that agree under the pack's
comparison rules. Each side is weighed by its distinct evidence bases
(`log(r / (1 - r))`, with `r` the product of the sources' prior means); shares are the
softmax of the weights. A conflict is resolved only if the top share beats the
runner-up by the pack's `min_margin` (default 0.5). An agent claim on the losing side of
a resolved conflict blocks (`CLAIM_OUTWEIGHED`). The trace re-checks sides, shares and
resolution.
**Rejected.** *Majority by count:* copies of one bad record would outvote a good
source. *Highest reliability wins:* no margin. *An LLM adjudicator:* off the gate.
**Consequences.** Shares rest on hand-set priors until outcomes update them; sources are
assumed independent.

## ADR-027: Missing information: required by the policy pack, ranked by blockers cleared

**Decision.** A field is missing when a `required_evidence` or `source_requirement` rule
fails, or a field rule is NOT_EVALUABLE for lack of a usable value; derived fields are
expanded to their missing inputs. Reason: absent, unverified, disputed or
uncorroborated. Items are ranked by whether they would clear every blocker, then by
blockers cleared, then by the strongest rule effect, then by field name; the trace
recomputes the ranking.
**Rejected.** *Expected value of information:* needs calibrated probabilities.
**Consequences.** `would_clear` is optimistic: it assumes the supplied value passes.

## ADR-028: Phase 4 replaced the conflict, policy and missing-information stubs

**Decision.** The stages `reliability_conflicts`, `policy_engine` and
`missing_info_ranker` hold no logic of their own; it lives in `core/conflicts/` and
`core/policy/`, which never import the engine. `ComponentVersions.source_priors` always
names the priors in use.

## ADR-029: Confidence is a decomposed weighted product, recomputed by the trace, labelled uncalibrated

**Decision.** Method `evidence_product_v1`: components in [0, 1] (claim support, source
reliability, optional agreement, conflict, completeness, policy flags), combined as
`prod(value ** weight)` with weights and the escalation threshold in the policy pack.
The scorer is a pure function; the trace recomputes every component and the overall,
and the breakdown is labelled `uncalibrated`.
**Rejected.** *Arithmetic mean:* zero support could hide behind completeness.
*Minimum:* only one component would matter. *Learned models:* need outcomes first.
**Consequences.** Neutral components are neutral and doubts compound; all constants are
hand-set.

## ADR-030: Self-consistency samples are inputs counted by the auditor, never produced by it

**Decision.** The integration re-runs the agent and submits the re-runs with the
proposal (`AuditPipeline.audit(proposal, samples)`). Samples must come from the same
agent, version and task. The trace records each sample's ID, hash and decision.
**Rejected.** *The auditor calling the agent:* breaks independence. *An agreement rate
reported by the agent:* self-grading.
**Consequences.** Agreement measures stability, not correctness.

## ADR-031: Phase 5 replaced the confidence stub; one definition of evidence bases

**Decision.** `claim_bases` (in `core/contracts/lineage.py`) is the one definition of
what a claim rests on; the conflict detector and the confidence scorer both use it.

## ADR-032: The verdict is a gate code; only a violated hard constraint blocks

**Decision.** `Verdict.code` is `ALLOW`, `ALLOW_WITH_WARNINGS`, `ESCALATE_TO_HUMAN` or
`BLOCK`: whether the proposed action may run. Only `policy_deny` blocks, and only when
the proposal violates the rule; a proposal that agrees with a hard limit gets a
warning. `compute_warnings()` and `decide_verdict()` live in the contracts, used by both
the engine and the trace.
**Rejected.** *Blocking contradicted claims:* a contradiction may be an extraction
error; a person should look.
**Consequences.** `AuditedDecision` carries `verdict`, `may_execute`, `requires_human`
and `blocked`.
**Revised (Phase 11, ADR-054).** A claim code *proves* false (a quote absent from the
file the auditor re-read, or a deterministic contradiction) can now block, through a
`claim_integrity` policy rule that denies. Blocking still happens only through
`policy_deny`, so this rule stands; a project can soften the rule to escalate.

## ADR-033: The trace is assembled only from per-stage stored artifacts

**Decision.** The pipeline writes inputs and every stage's output to an `ArtifactStore`
as canonical JSON under a content hash; the assembler reads them back, checks hashes and
receipts, and builds the trace from those alone.
**Consequences.** A record changed, added or lost mid-run fails the audit.

## ADR-034: A plain-language summary with validated citations, LLM optional

**Decision.** Every sentence of `AuditTrace.summary` cites a node of the trace; the
verdict and every blocker subject must be cited, and exactly the verdict's code named.
`TemplateSummarizer` is the default; `LLMSummarizer` keeps a model's answer only if it
passes every check.
**Consequences.** The check covers citations and the verdict, not every sentence's truth.

## ADR-035: An append-only, hash-chained audit log with a verify command

**Decision.** Table `audit_log`: one entry per stored record, written in the same
transaction, chaining hashes. SQLite triggers refuse UPDATE and DELETE. `python -m cli
verify` checks sequence, links, hashes, payloads, coverage, re-validation and an optional
anchor (`--expect-head`).
**Consequences.** Any edit, deletion, insertion or reordering is detected; truncation is
detected only with an anchor kept elsewhere.

## ADR-036: Replay from a trace, with version checks and replay-only LLM calls

**Decision.** `replay(trace, make_pipeline)` rebuilds the evidence store from the trace,
refuses a pipeline whose component versions differ (VERSION_MISMATCH), re-runs with
cached LLM answers only, and compares replay views: IDENTICAL, DIVERGED (with the first
divergent stage) or FAILED. `python -m cli replay --plugins DIR` rebuilds the auditor
from that plugin directory by version (ADR-049).
**Consequences.** Unversioned settings show up as DIVERGED, not VERSION_MISMATCH.

## ADR-037: Outcomes arrive through outcome adapters and are linked to their audit

**Decision.** An `OutcomeReport` (trace ID, adapter name, payload) goes to a plugin
`OutcomeAdapter`, which turns it into an `Outcome` and judges whether the proposed
decision was right (None for an escalation). The `FeedbackRecord` keeps the prediction
made before the outcome and the source checks (revealed facts compared with the
auditor's per-source observations). One outcome per audit. The shipped adapter is the
generic `revealed_decision`.
**Rejected.** *Clients posting a `correct` flag:* hides the judgement rule.
**Consequences.** Outcomes, feedback records and ledger entries are append-only and
logged.

## ADR-038: Source reliability is a Beta posterior with forgetting

**Decision.** Per source type, `Beta(alpha0 + correct, beta0 + wrong)` with counts
discounted by 0.98 before each check; each update publishes a new registry snapshot that
audits record and replay loads.
**Rejected.** *Plain accumulation:* degradation shows late. *A sliding window:* cliffs.
**Consequences.** A degrading source is caught within tens of checks (pinned by the
longitudinal test); certainty is capped at about 50 checks.

## ADR-039: Rolling-window calibration with guards and shrinkage, kept outside the trace

**Decision.** Every 10 judged outcomes, refit on the latest 300: no model below 30
points or 5 of either label; Platt below 150, isotonic from 150; shrink toward the base
rate. Pure Python, so a fit is reproducible. The calibrated probability is advisory and
attached to the `AuditedDecision`; the gate uses the raw score.
**Rejected.** *scikit-learn:* results can shift between versions and break ledger
recomputation.

## ADR-040: A learning ledger whose entries recompute themselves

**Decision.** Each reliability update and calibration refit is a `LedgerEntry` with
before, after and the triggering outcomes; entries are re-derived on load, and the
current learned state is read back from the latest entries.
**Rejected.** *A mutable parameters table:* a second copy that can drift.

## ADR-041: Error attribution is a Shapley game over counterfactual replays

**Decision.** Each candidate cause is an intervention on the stored audit's inputs
(corrected evidence, a missing field supplied, an admissible policy variant, the
calibrated gate, the reference agent). The audit is re-run for every subset (at most 6
players), and each intervention's exact Shapley share of the regret it removes is its
weight; the rest is IRREDUCIBLE_NOISE. The brief's seven causes are the categories, with
a detail code. The record recomputes its causes from its coalition table.
**Rejected.** *A rule cascade:* order-dependent. *An LLM judge:* not independent.
**Consequences.** Up to 64 replays per audit; joint defects split the weight.

## ADR-042: Attribution settings apart from policy packs; variants come from the pack

**Decision.** Attribution settings (YAML) hold regret costs, variant families and
admissibility; variants are generated from the policy and verification packs, one rule
at a time.
**Rejected.** *Costs in the policy pack:* a cost change would change every trace ID.

## ADR-043: Two reference modes: known truth and the production approximation

**Decision.** `simulator_truth` uses every true fact, expected-regret backtests and an
agent replay hook; it is available wherever a world with known truth exists (today: the
test kit). `production` uses only what outcomes revealed, realized-regret backtests with
a one-sided z test, and agent errors read from the trace.
**Consequences.** When an outcome does not reveal a relevant fact, that error becomes
noise in production mode.

## ADR-044: Attributions are append-only, logged, recomputing and never applied

**Decision.** Stored append-only and in the hash-chained log; the ID covers the trace,
mode, versions and judged-history size. Recommendations are deterministic templates;
nothing changes a policy, prior or threshold automatically.

## ADR-045: Domain demos through plugins only (retired in Phase 10)

The business-domain demos and their plugins were removed (ADR-048). The rule they proved
stands: a new kind of decision plugs in through data and adapters, never core changes.

## ADR-046: Outcome adapters may judge a proposal by its content

**Decision.** An optional `ContentJudge.judge_proposal(proposal, outcome)` on outcome
adapters, used by attribution to judge counterfactual proposals whose correctness
depends on what they say, not only their decision.
**Consequences.** Adapters without it judge by decision, as before.

## ADR-047: TrustChain becomes a plug-in auditor for AI agents; the REST service and SDK go

**Context.** Agents that make consequential choices (Claude Code, Cursor, Copilot,
Claude Desktop) need an independent audit at the moment they decide, inside the tool the
user already runs. A web service with a Python decorator does not reach them.
**Decision.** The integration surface becomes one MCP server (Phase 11) plus Claude Code
hooks and a skill (Phase 12). The FastAPI service (`api/`), the Python SDK (`sdk/`) and
their dependencies (fastapi, uvicorn, httpx2, opentelemetry) are removed in Phase 10. The
core, the learning loop and error attribution are kept unchanged.
**Rejected.** *Keeping REST alongside MCP:* two surfaces to secure and test for no user.
*A web UI:* the audit is delivered where the agent runs; a UI was built and discarded.
**Consequences.** Until Phase 11 the only entry points are the Python API, the CLI and
the eval.

## ADR-048: The demo domains go; a synthetic test kit keeps the tests

**Context.** The business-domain plugins, simulators and demos existed to prove
generality; the product now audits agent decisions, and keeping them would mean
maintaining five fake businesses.
**Decision.** Remove every domain plugin, simulator and demo. The generic tests keep
their intent by running against `tests/kit/`: two synthetic decision kinds
(`adopt_component`, `select_service`) with packs, priors, attribution settings, seeded
worlds, a mock agent and fixed scenarios. The kit mirrors the removed fixtures' random
draws and planted defects, so the statistical tests keep their meaning. The kit is a
test fixture; nothing shipped imports it.
**Rejected.** *Keeping one demo domain:* a business domain in a product that audits
agent decisions. *Rewriting tests from scratch:* loses years of edge cases for nothing.
**Consequences.** Statistical acceptance checks run on shorter, seeded runs; the
minutes-long report regenerations are gone with the reports.

## ADR-049: The CLI takes its plugin directory as configuration

**Decision.** `cli replay` and `cli attribute` take `--plugins DIR` (default: the
shipped `plugins/`), and rebuild packs, priors and attribution settings from that
directory's `policy_packs/`, `verification_packs/`, `source_priors/` and `attribution/`.
Outcome adapters come from `default_outcome_adapters()`, which registers only generic
adapters.
**Rejected.** *Hard-coded `plugins/<kind>` paths:* a project's own packs could never be
replayed.
**Consequences.** A trace audited with another directory's packs reports
VERSION_MISMATCH unless the same directory is given.

## ADR-050: The eval harness is parametric; its cases move to the test kit until Phase 11

**Decision.** `python -m evals.claim_verification --cases DIR --packs DIR --report PATH`.
The 16 labelled cases (65 claims) were translated into the kit's two decision kinds and
live in `tests/kit/eval_cases/`; the translation was checked to give the same status
for every claim in both modes. Phase 11 added a hand-labelled decision eval beside it
(ADR-061); the claim-verification cases stay in the kit.
**Rejected.** *Dropping the eval until Phase 11:* verifier quality would go unmeasured.
**Consequences.** No committed report; a test regenerates the report and pins its
headline numbers.

## ADR-051: A decision is a proposal: kinds, claims, a declaration and an optional action

**Decision.** An agent submits a decision (`architecture_decision`, `technical_decision`,
`project_decision`) or a `risky_action`; it becomes a `DecisionProposal` whose
`proposed_decision` is `approve` ("go ahead"). What the decision rests on becomes claims:
a quoted citation is a `cited.quote` claim, a value for a pack field (e.g.
`python.requires`) a structured claim, and anything else a free-text `claim.statement`.
Alternatives, risks, reversibility and impact go into an `agent.declaration` JSON source
the policy rules read; the tool call of a risky action goes into a new optional
`DecisionProposal.action`, left out of the stored JSON when absent so old hashes hold.
**Rejected.** *A new free-text claim kind in the core:* a `text`/`quote` field type in
the pack does the same with no new contract. *The agent's own counts of alternatives:*
the auditor counts the listed items itself.
**Consequences.** The core stays domain-agnostic; everything decision-specific lives in
the built-in decision pack (`plugins/decision_pack/`) and the `trustchain/` package.

## ADR-052: Quotes are checked by code; self-reported sources never support alone

**Decision.** A `quote` field type: the claim's value must appear in a cited excerpt
whole-word, ignoring case, spacing and typographic quotes, with `...` joining fragments
in order. Only code judges a quote; the LLM is never asked. A pack may list
`self_reported_source_types` (the decision pack: `agent.*`, `web.*`, `command.*`,
`user.*`): a claim whose only support comes from them is UNSUPPORTED
(`self_reported_only`). The auditor does no network fetching and runs no commands.
**Rejected.** *Fetching cited URLs:* network access from the auditor, unreproducible
pages, and an SSRF surface. *Trusting pasted command output:* the agent controls it.
**Consequences.** Auto-approval needs a verbatim quote of a project file or a
structured claim matched against one; paraphrases alone wait for a person.

## ADR-053: An `action` rule kind matches the tool call itself

**Decision.** `ActionRule` judges `DecisionProposal.action`: tool globs gate it; it
fails if a command regex matches, a touched path matches a glob, a path normalises
outside the workspace, or the command or written content matches a secret pattern.
Findings name the pattern, never the secret. The trace recomputes the findings, so a
stored result can't be edited into a pass. The risky-action pack sets the claim-support
and source-reliability confidence weights to 0, since actions carry no claims.
**Rejected.** *Shell parsing:* still evadable, and much more code. *Sandboxing:* not an
auditor's job; Phase 12's hook only gates the call.
**Consequences.** It is a deny-list: an obfuscated command (`$(echo rm) -rf /`), a
deletion inside a script, or a pattern nobody listed gets through. The eval shows
three such misses.

## ADR-054: `claim_integrity` rules block claims that code proves false

**Decision.** A `claim_integrity` rule fails when a claim is CONTRADICTED by the
deterministic layer or UNSUPPORTED as `quote_not_found` (configurable `checks`). Every
built-in decision pack denies on it. An LLM-only contradiction never triggers it.
**Rejected.** *Escalating every false claim:* the agent would learn nothing until a
person looks; a misquote is unambiguous. *Blocking LLM contradictions:* the LLM is never
the only gate.
**Consequences.** ADR-032 is revised. A project can soften the rule to escalate in its
policy file.

## ADR-055: An advisory LLM reviewer, severity-tiered and validated

**Decision.** An optional `independent_review` stage asks an LLM for concerns about the
audit so far (unconsidered risks or alternatives, requirement mismatches). Each finding
must cite IDs that exist in the audit (claims, evidence, rules...); invalid findings are
dropped and recorded. High severity escalates (`review_concern`), medium warns, low is
recorded only. It can add caution, never approve or clear a blocker. Calls are cached
and replayed; tests use MockLLM.
**Rejected.** *The reviewer as a gate that can pass decisions:* an LLM grading an LLM.
*Free-text output:* uncheckable citations.
**Consequences.** Off unless the project enables an LLM; then the trace names the
reviewer's version, provider, model and prompt.

## ADR-056: Corrections are computed from findings; an LLM may only reword them

**Decision.** One correction per blocker and warning (not the informational ones),
computed from the trace with a template per finding kind; a claim proven false by an
integrity rule is explained once. Severity follows the verdict: `must_fix` (blocks),
`should_fix` (escalates), `consider` (warns). IDs derive from (trace, finding, subject),
so `correction_problems()` checks a set against its trace. Optional LLM rewording keeps a
rewrite only for a known correction ID with non-empty, bounded text.
**Rejected.** *LLM-written corrections:* could invent requirements or retarget a fix.
**Consequences.** Corrections are recomputable; they are not stored in the trace.

## ADR-057: What happens after the verdict is an append-only event

**Decision.** `AuditEvent`s point at a trace: `human_decision` (approve or reject, and
the channel), `superseded` (a revision replaced it), `visibility` (shared or private, who
decided, why) and `outcome`. Each is stored and logged in one transaction; `verify_log`
also checks the lookup columns (trace, position, kind) against the logged JSON. An
audit's status is a fold over its verdict and events.
**Rejected.** *A mutable status column:* an edit would leave no trace.
**Consequences.** A trace stays final (ADR-009); history is replayable from the log.

## ADR-058: The product layer: a per-project service and a collector

**Decision.** A `trustchain/` package (it may import `core` and `plugins`; the core never
imports it) owns a project's `.trustchain/`: `audit.db`, `audits/`, `policy.yaml`. The
collector re-reads every cited file itself (inside the project only, at most 1 MB,
UTF-8 text, never `.trustchain/`), keeps whole-line excerpts around a found quote, the
closest passage around a missing one, pattern matches or the head of the file
otherwise; an unreadable file is cited by an evidence ID that resolves to nothing, so it
escalates. Requirement documents and config files join every case. The project's
`policy.yaml` disables, overrides or adds rules of the built-in pack, validated against
the same contracts; the merged packs are versioned by content.
**Rejected.** *Agent-supplied excerpts:* the agent would choose what the auditor reads.
*Following symlinks out of the project:* paths are resolved before the check.
**Consequences.** Replay of a project's audit rebuilds the current policy file's packs;
an audit made under an older policy reports a version mismatch.

## ADR-059: Every audit gets a readable record; private when unsure

**Decision.** Whatever the verdict, an audit gets `<id>.md` (the full trail: decision,
verdict, confidence, corrections, claims and evidence, conflicts, policy, review,
reasoning path, history, integrity) and `<id>.json` (trace, status, corrections, events),
in `audits/shared/` or `audits/private/`, each with an `INDEX.md`. Records are rendered
from the database and re-rendered on every event. A record is private when the agent
flags it, a confidential path or keyword matches, a secret pattern matches any text it
would contain, or a citation could not be read; only a person shares it again.
`.trustchain/.gitignore` always excludes the database and `private/`.
**Rejected.** *Records only for escalations:* every audit must be available.
*Letting the agent unflag a record:* it could leak what it was told to keep private.
**Consequences.** TrustChain never commits; sharing is the user's commit.

## ADR-060: One MCP server; a person's answer comes from the person

**Decision.** `trustchain-mcp` (MCP SDK 2.3) exposes `submit_decision`,
`decision_status`, `get_audit`, `list_audits`, `report_outcome` and `mark_confidential`.
When an audit is pending and the client supports form elicitation, the server asks the
user; on the 2026-07-28 protocol this rides an input-required round, so the audit runs
in a resolver, memoised per call, and is never duplicated. Otherwise the decision stays
pending for `trustchain approve|reject`, which refuses to run without an interactive
terminal and asks the user to type the end of the audit ID. The risky-action pack denies
those commands and writes to `.trustchain/`.
**Rejected.** *An approve tool over MCP:* the agent would approve itself. *Sampling the
client's model:* not independent.
**Consequences.** Known gaps: an agentic client may answer elicitation itself, and an
agent driving a pseudo-terminal could pass the terminal check; Phase 12's hooks are the
enforcement point.

## ADR-061: A hand-labelled decision eval, with known limits labelled honestly

**Decision.** `evals/decision_audit/` holds 47 hand-labelled decisions and actions over a
small project, each with a gold verdict and a reason; cases the auditor is known to get
wrong carry the right answer (`known_limit`). The harness runs each through the real
service with no LLM; `REPORT.md` is generated and a test checks it is current and pins
the headline numbers (accuracy, unsafe auto-approvals, BLOCK precision and recall).
**Rejected.** *Labelling to the system's output:* would hide the misses.
**Consequences.** The labels were written alongside the rules, so the eval measures
conformance to intent on a small set, not accuracy in the wild. It already caught one
rule bug (a credential pattern that missed `DB_PASSWORD = "..."`).

## ADR-062: The repository is the Claude Code plug-in

**Decision.** The repository root carries `.claude-plugin/plugin.json` (the MCP server),
`hooks/hooks.json` and `skills/trustchain/SKILL.md`, plus a one-entry marketplace whose
plug-in source is `.`. The MCP server and the hooks run from the plug-in's own uv
environment, created from the lockfile by a SessionStart hook (`hooks/setup.sh`);
`hooks/run.sh` runs the installed `trustchain-hook` script directly and falls back to
`uv run`. A test checks the manifests against the code: versions, script names, hook
events and tool matchers.
**Rejected.** *A separate plug-in directory or repository:* a marketplace install
copies only the plug-in's directory, so it could not reach the Python packages beside
it. *Publishing to PyPI and `uvx`:* a release step the project does not need yet.
**Consequences.** Installing needs uv on the PATH; the first session pays for `uv sync`.
The other clients (Cursor, VS Code, Claude Desktop) use the same MCP server without the
hooks.

## ADR-063: Several processes share one database; the gate's quick check is cheap

**Context.** The MCP server and every hook invocation are separate processes appending
to the same hash-chained log. Every Bash and file-edit call passes through the
PreToolUse hook, synchronously.
**Decision.** File databases run in WAL mode with a 15-second busy timeout, and every
transaction starts with `BEGIN IMMEDIATE`, so two writers that each read the chain's head
cannot both append after it. The gate imports only the standard library and
`core.action_match` (the matcher the trace itself uses, moved out of the contracts) and
reads the project's effective action rules from a JSON cache keyed on the policy and
pack files' sizes and modification times. A call no rule matches costs about 0.3 s, most
of it Python start-up; a matched call loads the service and is audited (about 1 s more).
**Rejected.** *A long-running daemon:* lower latency, but a process to manage and a socket
to secure. *One file per writer:* the chain would no longer be one sequence.
**Consequences.** A test races three processes appending to one log. The rule cache sits
outside the hash chain; editing it could hide a rule from the gate (not from the audit
of a submitted action). Writes to `.trustchain/` are denied by the risky-action pack,
which is itself a deny-list.

## ADR-064: Tool-call captures are logged records the agent did not write

**Decision.** The PostToolUse and PostToolUseFailure hooks record each Bash, PowerShell,
file and web tool call as a `ToolCapture` (observer, session, call ID, tool, target,
input, whether it succeeded, output, output hash and length) in an append-only `captures`
table, each appended to the hash-chained log in the same transaction. Shell and web
output is kept up to 100,000 characters (hashed in full); file reads and writes keep only
hashes, and what a write puts in a file is never stored as text. `verify_log` also checks
that the lookup columns agree with the logged JSON. The hooks run asynchronously.
**Rejected.** *Re-running commands to observe them:* side effects, and not the run the
agent saw. *Reading the transcript file:* its format is internal to Claude Code.
**Consequences.** A capture proves what ran and what it printed, not that the command
was a meaningful check. An asynchronous capture can land after the agent's next call.

## ADR-065: Gated tool calls are events; a person's approval covers one identical call

**Decision.** A PreToolUse audit is an intercepted `risky_action` (origin
`intercepted`), and what became of its call is a `tool_call` event: prompted, held,
allowed, ran, failed, not run. The hook asks through Claude Code's permission prompt
only in modes where a person surely sees it (`default`, `plan`, `auto`; `acceptEdits`
for shell commands only); otherwise it denies and holds the audit for `trustchain
approve`. A person's approval lets through one call with the same fingerprint (tool,
whitespace-normalised command, normalised paths, content hash), once; an automatic
approval never does. A prompted call that ran is recorded as the user's approval through
`client_prompt`, marked as inferred; one that has not run a minute later, as their
rejection.
**Rejected.** *Always `ask`:* `dontAsk` and non-interactive runs turn it into a silent
deny, and `bypassPermissions` might not ask a person at all. *A standing approval per
command:* one approval would cover every later run.
**Consequences.** Claude Code tells hooks nothing when a user denies a prompt, so the
rejection is inferred from silence, after a delay. Whether `ask` prompts for file edits
under `acceptEdits` was not verified, so those calls are held.

## ADR-066: Captured command output is evidence; output the agent could have typed is not

**Decision.** A command citation is matched to the latest capture of the same
(whitespace-normalised) command in the last 24 hours. Its output becomes a
`harness.command_output` source (prior Beta(7, 3)) that can support a claim, replacing
anything the agent pasted; a pasted output that differs is noted on the record. A command
that can print literal text (a printer such as `echo` or `Write-Output` at the start of
any segment, a heredoc, an interpreter given inline code) stays `command.output`,
self-reported. A cited command that was neither captured nor pasted is an unreadable
citation and escalates. Web fetches stay self-reported.
**Rejected.** *Treating every capture as independent:* `echo "12 passed"` would prove
anything. *Never treating captures as evidence:* the main thing the hooks observe would
be wasted.
**Consequences.** The printer list is a deny-list: an agent can write a script that
prints a fake result and run it. The record names the exact command.

## ADR-067: Only a person's outcome reports are learned from; attribution runs per project

**Decision.** `trustchain outcome <id> <status>` (interactive terminal, confirmed like
`approve`, denied to the agent by the risky-action pack) records a person's report. A
report of `held_up`, `reverted`, `failed` or `overruled` on an approved decision goes to
the learning loop through the `decision_outcome` adapter (held up means going ahead was
right; the others, wrong); revealed facts (`--fact FIELD=VALUE`) are checked against the
sources the audit read. A report the loop refuses records nothing. Audits use the learned
reliability registry; records show the calibration status. The agent's `report_outcome`
is recorded but not learned from. `trustchain attribute` defaults to the project, in
production mode, with the decision pack's attribution settings.
**Rejected.** *Learning from the agent's reports:* the agent would grade its own
decisions; no agent grades itself.
**Consequences.** Learning needs a person to report outcomes, so it will be slow and
sparse; calibration stays inactive until enough outcomes exist.

## ADR-068: Undeclared decisions are detected at the end of the agent's turn

**Decision.** The Stop hook reads the captures since its last check. Edits to files that
usually carry a decision (dependency manifests, CI, container and infrastructure files,
migrations; per-category globs, overridable in `hooks.decision_files`) and commands that
add a dependency are changes. A change is covered when a decision the agent itself
submitted names its path, file name or package in its title, decision, rationale, claim
statements, cited sources or action (not in the config files every audit sweeps in).
Uncovered changes become one detected decision per category (`origin: detected`), which
every decision pack escalates (`declared_by_the_agent`). With an LLM configured, the
model may add up to three decisions from the agent's final message; each must cite a
real change or quote the message, or it is dropped. The hook blocks the stop once with
the list, and asks the agent to resubmit each with `revises`.
**Rejected.** *Parsing the transcript for decisions:* an internal format, and the agent's
own words are what is being audited. *Blocking until submitted:* Claude Code caps
consecutive stop blocks, and a person decides either way.
**Consequences.** Coverage is a name match, so a decision that mentions a package in
passing covers it, and decisions made only in prose are found only with an LLM.
