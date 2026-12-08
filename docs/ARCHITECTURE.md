# TrustChain AI: Architecture

> Status: **Phase 12.** The domain-agnostic auditor core (evidence with provenance, claim
> verification, conflicts, policy, missing information, confidence, gate verdicts, a
> hash-chained audit log, replay, learning from outcomes, error attribution) audits
> agents' decisions and risky actions through a built-in decision pack, a product layer
> (`trustchain/`) that owns a project's `.trustchain/` folder, the `trustchain-mcp` server
> and the `trustchain` CLI (§10), and a Claude Code plug-in whose hooks gate risky tool
> calls, capture what the agent ran and catch undeclared decisions (§11).

## 1. What the system does

An AI **agent** is about to make a decision, for example adopt a library, pick a
database or run a risky command. It submits a **DecisionProposal**: the decision, the
claims it relies on, the evidence it cites, the tools it called and its rationale.

TrustChain is an **auditor that is independent of the agent**. It does not trust the
proposal. It fetches the evidence itself, reads its own observations from it, checks
every claim against the evidence that claim cites, looks for conflicts and gaps, applies
policy deterministically, scores its confidence, and issues a **Verdict** on whether the
proposed action may run: `ALLOW`, `ALLOW_WITH_WARNINGS`, `ESCALATE_TO_HUMAN` or `BLOCK`.
Every verdict comes with an **AuditTrace**, a machine-readable record of the whole chain,
and a plain-language summary whose every sentence cites the trace:

```
proposal → evidence used → observations → claim verifications → conflicts / missing info
         → policy results → confidence → verdict → outcome → error attribution
```

The trace is not written after the fact. Each record in it is produced by deterministic
code while the verdict is being computed, and the trace refuses to exist if its pieces
don't fit together (§6).

### Design principles

The code and ADRs refer to these by number.

1. **The audit trail is a byproduct of computation, never a post-hoc narrative.**
   Verdict, confidence and trace come from deterministic code working on structured
   records. An LLM may check free text against cited evidence and phrase summaries. It
   may not decide, score, or override policy.
2. **Every claim links to evidence, and every piece of evidence has provenance:** source
   ID, timestamp, content hash and extraction method.
3. **Hard policy constraints are enforced by a deterministic policy engine.** Neither the
   agent nor an LLM can override them.
4. **More than yes or no:** the auditor abstains (escalates) when confidence is low or
   conflicts are unresolved, and blocks only an action that violates a hard rule.
5. **Replayable:** same inputs + same component versions ⇒ same verdict. LLM calls are
   cached; a MockLLM covers tests and offline work.
6. **Learning must be measurable** (calibration error, source-reliability trajectories),
   not just claimed.
7. **Every LLM-produced rationale is validated:** every ID it cites must exist in the
   evidence graph.

## 2. The trust boundary

```
agent side (untrusted)                  auditor side (core/, independent)

AI agent                DecisionProposal
  claims + citations   ----------------->   resolve the cited evidence itself
  tool calls                                read its own observations (obs_)
  rationale                                 verify every agent claim (clm_)
                                            conflicts, policy, missing info,
                       <-----------------   confidence, verdict, cited summary
                        AuditedDecision            ^
                                                   | raw content, re-checked
                                             evidence store
```

The agent's claims are hypotheses. Its citations may be wrong, missing or invented; an
invented one stays in the trace as an unresolved reference and blocks approval
(ADR-006). Policy is evaluated only on the auditor's observations and on claims the
auditor verified (ADR-008). Who asserted anything is visible in its ID prefix
(ADR-003): `clm_`/`tc_`/`prop_` for the agent, `obs_`/`cv_`/`pr_`/`cf_`/`mi_`/`om_`/`vd_`
for the auditor, `src_`/`ev_` for the evidence store.

## 3. One audit, step by step

`default_pipeline(store, policies=, packs=, reliability=, reviewer=, ...)` builds ten
stages, eleven with an LLM reviewer (ADR-013, ADR-055). Each implements `run(AuditContext) -> StageOutput`; the pipeline records one
`AuditStep` per stage from what the stage returned and stores every output as a hashed
artifact (ADR-033).

| # | Stage | What it does | Logic in |
|---|---|---|---|
| 1 | resolve | resolve the cited evidence and sweep the case file; unknown refs → `unresolved_refs` | `core/engine/stages` |
| 2 | observe | read the auditor's own observations through the verification pack's field map; recompute derivations | `core/verification/observe.py` |
| 3 | verify claims | SUPPORTED / CONTRADICTED / UNSUPPORTED (+ reason) per claim, in layers: field map, derivations, claim-guided parse, LLM entailment with verbatim quotes | `core/verification` |
| 4 | omissions | material facts observed but never claimed | `core/verification/omissions.py` |
| 5 | conflicts | sides weighed by source reliability; resolved only on a clear margin | `core/conflicts` |
| 6 | policy | one PASS / FAIL / NOT_EVALUABLE per rule, in every world of an unresolved conflict | `core/policy/evaluate.py` |
| 7 | missing info | what is missing and why, ranked by the blockers each item would clear | `core/policy/missing.py` |
| (7b) | independent review | optional, advisory LLM findings that must cite trace IDs; high severity escalates, medium warns, never approves | `core/review`, `core/engine/stages/review.py` |
| 8 | confidence | decomposed, **uncalibrated** weighted product | `core/contracts/confidence.py` |
| 9 | decide | blockers, warnings, verdict code | `core/contracts/verdict.py` |
| 10 | trace | assembled from the stored artifacts only, plus a cited summary | `core/engine/stages/trace.py`, `core/explain` |

The logic packages (`core.verification`, `core.conflicts`, `core.policy`,
`core.explain`, `core.ledger`, `core.feedback`) never import `core.engine`; a test
checks this in a fresh interpreter.

## 4. Plugins: what a deployment supplies

The core knows no kind of decision. A deployment supplies data, in a **plugin
directory** with one folder per kind (ADR-049):

| Folder | Holds | Loaded by |
|---|---|---|
| `verification_packs/*.yaml` | field types, units, tolerances, aliases, materiality; a field map per source type; derivations (ADR-020) | `PackRegistry.from_dir` |
| `policy_packs/*.yaml` | rules of seven generic kinds (threshold, required evidence, forbidden, human approval, source requirement, `action`, `claim_integrity`); conflict margin; confidence weights and threshold (ADR-025) | `PolicyRegistry.from_dir` |
| `source_priors/*.yaml` | a Beta reliability prior per source type (ADR-016) | `SourceRegistry.from_yaml` |
| `attribution/*.yaml` | regret costs, policy-variant families, admissibility (ADR-042) | `AttributionRegistry.from_dir` |

Packs are selected by `task.kind` and versioned by content hash; every trace records the
versions it used. Code plugins live in the `plugins/` package: four format adapters
(text, tool output, DB row, API response) that turn raw records into evidence with
re-readable spans, a text-excerpt and a JSON-document adapter for the files the decision
collector re-reads, the Anthropic LLM provider, and the generic `revealed_decision`
outcome adapter.

The one shipped plugin directory is the **decision pack** (`plugins/decision_pack/`):
one policy pack per decision kind (`architecture`, `technical`, `project`,
`risky_action`), a verification pack with the `cited.quote`, `claim.statement`,
declaration and config fields, and hand-set source priors (a project's requirement and
config files high, web pages low, the agent's own declaration uninformative). Web,
command and user citations are self-reported: they never support a claim alone
(ADR-052). A project edits the pack through `.trustchain/policy.yaml` (ADR-058). The
generic tests use the kit's packs in `tests/kit/plugins/` (§9).

## 5. Verdict rules

The auditor **gates** the agent's proposed action; it does not redo the task (ADR-007,
ADR-032). `compute_blockers()`, `compute_warnings()` and `decide_verdict()` live in
`core/contracts/verdict.py`; the decide stage uses them to build the verdict and the
trace uses them to check it.

| Blocker | Raised by | Level |
|---|---|---|
| `policy_deny` | a failing DENY rule the proposal violates (an APPROVE against a hard field rule, or any failing forbidden rule) | **BLOCK** |
| `policy_escalate` | a failing rule whose effect is `escalate` | escalate |
| `policy_not_evaluable` | a NOT_EVALUABLE rule whose effect is `deny` or `escalate` | escalate |
| `unresolved_conflict` | a conflict with no resolution | escalate |
| `claim_outweighed` | a resolved conflict with an agent claim on a losing side | escalate |
| `blocking_missing_info` | missing info with impact `blocking` | escalate |
| `claim_contradicted` | an agent claim its own citations contradict | escalate |
| `material_omission` | a material fact no agent claim mentions | escalate |
| `unresolved_reference` | each ID in `unresolved_refs` | escalate |
| `low_confidence` | `confidence.overall < escalation_threshold` | escalate |
| `review_concern` | a high-severity finding of the LLM reviewer | escalate |

Warnings: `policy_deny_agreed`, `policy_flag`, `claim_unsupported`, `llm_only_support`,
`degrading_missing_info`, `conflict_resolved`, `review_concern` (medium severity).
A failing `claim_integrity` rule is a `policy_deny`: a claim code proves false (a
contradicted structured claim, a quote not found in the cited file) blocks (ADR-054). A
failing `action` rule judges the proposed tool call itself (ADR-053). Then: **BLOCK** if any blocker blocks;
**ESCALATE_TO_HUMAN** on any other blocker; **ALLOW_WITH_WARNINGS** on warnings only;
**ALLOW** otherwise. The verdict must list exactly these blockers and warnings.

## 6. What validation guarantees

Every contract is frozen and closed (ADR-005). Building or loading an `AuditTrace`
re-checks, among others: ID prefixes and uniqueness; that every auditor reference
resolves and every dangling agent reference is listed; the proposal hash and input
fingerprint; every evidence quote against the evidence content; the verification
rules per status; policy evidence and forbidden-rule findings; conflict sides, shares
and resolutions; the missing-information ranking; every confidence component and the
overall; blockers, warnings and the verdict code; and that every sentence of the
summary cites a node of the trace. A trace that breaks one of these cannot be built or
loaded. JSON Schemas in `docs/schemas/` are generated from the models and drift-tested
(ADR-011); cross-references are Pydantic-only.

## 7. Confidence, outcomes, learning and attribution

- **Confidence** (ADR-029): claim support, source reliability, optional agreement over
  re-runs of the agent, conflict, completeness and soft-rule flags, combined as
  `prod(value ** weight)`; labelled `uncalibrated`.
- **Outcomes** (ADR-037): an `OutcomeReport` is read by a named outcome adapter into an
  `Outcome`, linked to its audit, and judged against the proposed decision. Revealed
  facts are checked against the auditor's per-source observations.
- **Learning** (ADR-038 to ADR-040): source reliability becomes a Beta posterior with
  forgetting, published as a new, replayable registry version; calibration is refitted
  on a rolling window (Platt, then isotonic, shrunk to the base rate) and attached to
  the `AuditedDecision` as advisory. Every update is a ledger entry that recomputes
  itself.
- **Error attribution** (ADR-041 to ADR-044): every judged audit with regret is
  attributed to the brief's seven causes by counterfactual replays and exact Shapley
  shares, in `simulator_truth` (where a world with known truth exists) or `production`
  mode, aggregated by cause, source and agent with deterministic recommendations that
  are never applied automatically.
- **In a project** (ADR-067): only a person's report (`trustchain outcome`) on a
  decision that went ahead is learned from, through the `decision_outcome` adapter
  (held up = going ahead was right; reverted, failed, overruled = wrong). Later audits
  use the learned reliability registry; each record shows the calibration status.
  `trustchain attribute` runs in production mode on the project's audits with the
  decision pack's attribution settings.

## 8. Determinism, replay and the audit log

Run metadata (run ID, wall-clock times) lives only in `trace.run`; everything else is a
function of the inputs and the component versions (ADR-010). `replay(trace,
make_pipeline)` rebuilds the evidence store from the trace, refuses a pipeline whose
versions differ, answers LLM calls from the cache only, and reports IDENTICAL, DIVERGED
(first divergent stage) or FAILED (ADR-036). Stored traces, outcomes, ledger entries and
attributions are covered by an append-only, hash-chained log whose tables refuse UPDATE
and DELETE (ADR-035).

```bash
uv run python -m cli verify    --db audit.db [--expect-head sha256:...]
uv run python -m cli replay    --db audit.db --all [--plugins DIR] [--live-store]
uv run python -m cli attribute --db audit.db --all [--save] [--report] [--plugins DIR]
uv run python -m cli attribute --db audit.db --verify [--plugins DIR]
```

## 9. The test kit

`tests/kit/` is a test fixture, never imported by shipped code (ADR-048). It holds two
synthetic decision kinds with full plugin directories:

- `adopt_component`: a vendor quote, a component-request row, a design-review API and an
  FX tool; used by the verification, planted-claim and verdict tests.
- `select_service`: a requirements document, a decision register and a vendor-registry
  API; used by the policy, confidence, learning and attribution tests.

It also holds seeded worlds that hide the true risk and reveal outcomes later (one with
a source that degrades, one with planted causes), a deterministic mock agent with a
buggy canary version, fixed scenarios, the learning and attribution drivers, and the 16
labelled eval cases.

## 10. The product layer: from a submission to a record

```
agent ──submit_decision──▶ trustchain-mcp ─▶ TrustChain (trustchain/service.py)
                                               │ Collector: re-read cited files, sweep
                                               │   requirements + config, build proposal
                                               │ Packs: decision pack + policy.yaml edits
                                               ▼
                                     core pipeline ─▶ AuditTrace (stored, logged)
                                               │ corrections (core/corrections)
                                               │ confidentiality → shared | private
                                               ▼
              .trustchain/audits/<shared|private>/<id>.md, <id>.json, INDEX.md
person ◀── MCP elicitation (if the client supports it) or `trustchain approve|reject`
              └─▶ AuditEvent (human_decision) ─▶ status fold ─▶ records re-rendered
```

- **Submission** (`trustchain/submission.py`, ADR-051): a kind, the decision, rationale,
  alternatives, risks, reversibility, impact, claims with typed citations (file + quote,
  web, command, user) or a structured field, an optional tool call, a confidential flag,
  and `revises` for a resubmission.
- **Collector** (`trustchain/collect.py`, ADR-058): the auditor, not the agent, reads
  each cited file (inside the project, at most 1 MB, UTF-8, never `.trustchain/`) and
  keeps whole-line excerpts around a found quote or the closest passage around a missing
  one. An unreadable file is cited by an ID that resolves to nothing, so it escalates.
  Requirement documents and config files (`pyproject.toml`, `package.json`,
  `.python-version`) join every case. Alternatives, risks, reversibility and impact go
  into an `agent.declaration` source the rules read.
- **Packs** (`trustchain/config.py`): the built-in decision pack with the project's
  `disable` / `override` / `add` / `confidence` edits, validated against the same
  contracts and versioned by content.
- **Corrections** (`core/corrections`, ADR-056): one per blocker and warning, computed
  from the trace; IDs derive from (trace, finding, subject), so a set can be checked
  against its trace. An LLM may only reword them.
- **Events and status** (`core/ledger/events.py`, ADR-057): human decisions, supersession
  by a revision, visibility changes and outcomes are append-only events in the same
  hash-chained log. Status (approved, pending, rejected, blocked, superseded) is a fold
  over the verdict and the events: ALLOW is approved at once, BLOCK is blocked, the
  rest are pending until a person answers.
- **Records and confidentiality** (`trustchain/records.py`, `trustchain/confidential.py`,
  ADR-059): every audit gets a Markdown record and its JSON, re-rendered from the
  database on every event. A record is private when the agent flags it, a confidential
  path or keyword or a secret pattern matches, or a citation was unreadable; only a
  person makes one shared again.
- **Human approval** (`trustchain/mcp_server.py`, `cli/project.py`, ADR-060): the MCP
  server asks through form elicitation inside `submit_decision` (an input-required round
  on the 2026-07-28 protocol; the audit is memoised so it runs once). Without it, the
  audit stays pending until `trustchain approve|reject` is run in an interactive
  terminal. No MCP tool approves anything, and the risky-action pack denies the agent
  those commands and writes to `.trustchain/`.

## 11. The Claude Code plug-in

```
Claude Code ──PreToolUse──▶ trustchain-hook pre-tool-use
                              │ gate.py: tool input → action; project's action rules from a
                              │   JSON cache (stdlib only, ~0.3 s per call)
                              ├─ no rule matches ─▶ (no output: Claude Code's own permissions)
                              └─ matched ─▶ service: audit as an intercepted risky_action
                                   BLOCK ─▶ deny + corrections to the agent
                                   needs a person, prompt certain ─▶ ask (audit in the prompt)
                                   needs a person, no prompt ─▶ deny, hold for `trustchain approve`
                                   a person approved this exact call ─▶ allow once
Claude Code ──PostToolUse(Failure), async──▶ capture (hash-chained) + gated call ran/failed
Claude Code ──Stop──▶ expire unanswered prompts; detect undeclared decisions ─▶ block once
```

- **Packaging** (ADR-062): the repository root is the plug-in (`.claude-plugin/`,
  `hooks/hooks.json`, `skills/trustchain/`) and a one-entry marketplace. The MCP server
  and the hooks run from the plug-in's own uv environment (`hooks/setup.sh` at session
  start; `hooks/run.sh` calls the installed `trustchain-hook` directly).
- **Several processes, one database** (ADR-063): the MCP server and every hook open the
  same `.trustchain/audit.db`. File databases run in WAL mode with a busy timeout and
  `BEGIN IMMEDIATE`, so concurrent appends to the hash chain serialise instead of
  forking it. The gate's quick check imports only the standard library and
  `core.action_match`, the same matcher the trace uses.
- **Captures** (ADR-064): every Bash, PowerShell, file and web tool call is recorded as a
  `ToolCapture` in an append-only table on the log. Shell and web output is kept (up to
  100,000 characters, hashed in full); file reads and writes by hash only.
- **Gated calls** (ADR-065): a `tool_call` event records each stage (prompted, held,
  allowed, ran, failed, not run). A person's approval covers one call with the same
  fingerprint (tool, normalised command, normalised paths, content hash), once. A call
  that ran after Claude Code's prompt is recorded as the user's approval through
  `client_prompt`, marked as inferred; one that never ran within a minute, as their
  rejection.
- **Captured output as evidence** (ADR-066): a command citation is matched to the
  latest capture of the same command in the last 24 hours. Its output is a
  `harness.command_output` source the agent did not write, so it can support a claim;
  a command that can print literal text (`echo`, heredocs, inline code) stays
  self-reported, and a pasted output that differs from the capture is noted.
- **Undeclared decisions** (ADR-068): the Stop hook groups uncovered changes to decision
  files and dependency-adding commands into detected decisions (`origin: detected`);
  every decision pack escalates an origin other than `declared`. A change is covered
  when a decision the agent submitted names its path, file name or package in its
  text, cited sources or action. An optional LLM pass may add decisions it can back
  with a change ID or a quote from the agent's final message.

### Checking the plug-in live

The hooks are tested with the JSON Claude Code sends, but not inside a running session.
To check them live, in a scratch project with the plug-in installed:

1. `/plugin` lists `trustchain` with its MCP server connected; `/hooks` lists the
   PreToolUse, PostToolUse, PostToolUseFailure, Stop and SessionStart hooks.
2. Ask the agent to run `ls`: no prompt from TrustChain, no audit.
3. Ask it to run `rm -rf build` (default mode): Claude Code's permission prompt shows the
   TrustChain audit. Answer yes: `trustchain audits show <id>` lists the call as
   prompted, then ran, and the decision as the user's (inferred). Repeat and answer no:
   after the agent's turn ends and a minute passes, the next stop records it rejected.
4. Start with `--permission-mode bypassPermissions` and ask for `git push --force`: the
   call is denied and held. Run `trustchain approve <id>` in a terminal and ask the
   agent to retry: it runs once; a third attempt is held again.
5. Ask it to run `trustchain approve <id>` itself: blocked.
6. Ask it to add a dependency without mentioning TrustChain: at the end of the turn the
   Stop hook lists an undeclared dependency change and the agent submits it with
   `revises`.
7. Ask it to run the tests and then submit a decision citing the test command: the
   record shows a `harness.command_output` source captured by the hook.
8. Under `acceptEdits`, ask it to write `.env`: denied and held (a prompt is not certain
   for file edits in that mode).
9. `trustchain verify` passes after all of the above.

## 12. Layout

```
core/attribution/   error attribution: counterfactual replays, policy variants and backtests, Shapley games, reports
core/conflicts/     conflicting evidence across sources, weighed by source reliability
core/contracts/     Pydantic v2 data contracts (domain-agnostic) and the rules the trace re-checks
core/corrections/   corrections computed from a trace's findings, and their optional LLM rewording
core/engine/        auditor pipeline: context, stages, per-stage artifact store, in-memory evidence store
core/evidence/      adapter protocol, span checks, SQLite evidence store, source reliability
core/explain/       plain-language summary: template and LLM summarizers (cited, validated)
core/feedback/      outcome adapters, source checks, Beta reliability updates, calibration, learning ledger
core/graph/         evidence graph: build, lineage and for/against queries, rendering, persistence
core/ledger/        append-only, hash-chained audit log, post-verdict events and the verifier
core/policy/        policy packs, rule evaluation, missing information and its ranking
core/replay/        replay an audit from its trace and compare
core/review/        the advisory LLM reviewer and the validation of its findings
core/storage/       the SQLite database (SQLAlchemy Core tables)
core/verification/  claim verification: packs, matchers, observations, verifier, omissions, LLM layer
plugins/            format adapters, the Anthropic LLM provider, generic outcome adapters,
                    and the built-in decision pack (plugins/decision_pack/)
trustchain/         the product layer: submissions, collector, project config, confidentiality,
                    records, the per-project service and the MCP server
trustchain/claude_code/  the Claude Code hooks: the gate, the hook handlers, the undeclared-decision detector
.claude-plugin/     the plug-in manifest and its one-entry marketplace
hooks/, skills/     the plug-in's hook configuration and scripts, and its skill
cli/                trustchain verify / replay / attribute / pending / approve / reject / outcome / audits
evals/              the decision eval (47 labelled cases, REPORT.md) and the claim-verification harness
docs/               this file, DECISIONS.md, schemas/, examples/
tests/              one folder per core package, plus cli, evals, plugins, scenarios, the kit and layout rules
```

Dependency direction (enforced by `tests/test_architecture.py`): `core` imports nothing
else in the project; `plugins` imports `core`; `trustchain` imports `core` and `plugins`;
`cli` and `evals` import all three; nothing shipped imports `tests`.

## 13. Known limits

See the decision eval report and ADR-053, ADR-060, ADR-063 to ADR-068.

- The action rules are a deny-list a reworded command can evade, and the gate sees only
  Claude Code's own shell and file tools (not, say, an MCP tool that runs commands).
- Reversibility and impact are self-declared; without an LLM nothing checks a
  free-text claim's meaning.
- An agentic client could answer an elicitation itself, and an agent driving a
  pseudo-terminal could pass the CLI's terminal check.
- A user's answer in Claude Code's permission prompt is inferred from whether the call
  ran; an agent can also write a script that prints fake test output and run it (the
  record names the command, so a person can see it).
- The gate's rule cache and the Stop hook's progress table are not on the hash chain;
  an agent with a shell could edit them (the risky-action rules deny writes to
  `.trustchain/`, which is a deny-list too).
- The hooks have not been run inside a live Claude Code session in this repository's
  tests (see the checklist in §11).
