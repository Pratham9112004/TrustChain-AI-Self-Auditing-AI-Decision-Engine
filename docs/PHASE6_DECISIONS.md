# Phase 6 decisions: verdict and audit trail

Every design choice made while building Phase 6, with the reason behind it and the main
alternative that was rejected. The short, durable versions are ADR-032 to ADR-036 in
[DECISIONS.md](DECISIONS.md); this note is the complete log, including the small calls
that don't merit an ADR. Choices A1 to A3 and C1 were confirmed by the project owner
before implementation; the rest were made during the build.

Each entry gives the **decision**, **why**, what it was chosen **instead of**, and
**where** it lives.

---

## A. The verdict

**A1. The verdict is a gate on the agent's proposed action: `ALLOW`,
`ALLOW_WITH_WARNINGS`, `ESCALATE_TO_HUMAN` or `BLOCK`.** (confirmed)
`DecisionProposal.proposed_decision` keeps approve / deny / escalate; the verdict rules on
whether that action may execute. `Verdict.decision` is replaced by `Verdict.code` and
`Verdict.proposed_decision`; `may_execute` is true for the two ALLOW codes and
`requires_human` for ESCALATE.
- *Why:* the auditor checks the agent; it does not redo the task (ADR-007). A gate code
  says exactly that, works the same in every domain, and lets an approve and a deny be
  allowed or blocked by the same rule.
- *Instead of:* keeping APPROVE / DENY / ESCALATE as the verdict, which mixes "what should
  happen to the case" with "may the agent's action run" and needs an extra rule for
  which of DENY or ESCALATE to pick.
- *Where:* `core/contracts/verdict.py`, `core/contracts/audited.py`.

**A2. Only a violation blocks.** (confirmed)
A hard rule that fails with effect DENY blocks an APPROVE proposal. A DENY or ESCALATE
proposal agrees with it, so it gets the `policy_deny_agreed` warning instead. A failing
**forbidden** rule (a forbidden tool, source or decision) always blocks, whatever was
proposed: it judges the process, not the outcome.
- *Why:* denying a loan whose DTI is over the cap is the right action; blocking it would
  turn a correct denial into a stuck case. A forbidden tool call, on the other hand, has
  already happened, and no proposed outcome makes it acceptable.
- *Instead of:* every hard DENY failure blocking every proposal.
- *Where:* `violates_deny()` in `core/contracts/verdict.py`. A forbidden-rule result is
  recognised by its non-empty `subject_ids`, which only forbidden rules set (the trace
  recomputes them, ADR-024).
- *Seen in the demo:* "conflicting file, deny" is still BLOCK, because the agent ran a
  forbidden hard credit pull, while the DTI cap on the same proposal is only a warning.

**A3. Every other blocker escalates.** (confirmed)
Contradicted claim, material omission, unresolved reference, outweighed claim, policy
ESCALATE, a NOT_EVALUABLE blocking rule, unresolved conflict, blocking missing
information and low confidence all give `ESCALATE_TO_HUMAN`.
- *Why:* these say "we can't be sure", not "this is forbidden". A person can resolve
  them, and abstaining is never unsafe.
- *Instead of:* blocking on contradicted claims (a contradiction may be an extraction
  error; a person should look).

**A4. `decide_verdict(blockers, warnings)` is the whole rule, and the contract enforces
it.** Any BLOCK-level blocker gives BLOCK; else any blocker gives ESCALATE; else any
warning gives ALLOW_WITH_WARNINGS; else ALLOW. Each `BlockerCode` has a fixed level in
`BLOCKER_LEVEL` (only `policy_deny` is BLOCK). The `Verdict` validator refuses a code
that does not follow from its own blockers and warnings.
- *Why:* one definition, used by the engine and by the trace check, so they can't drift.
- *Instead of:* the decision living only in the engine stage, where a hand-written trace
  could claim any code.

**A5. Warnings are computed like blockers and checked like blockers.**
`compute_warnings()` gives: `policy_flag` (a FLAG rule failed or could not be
evaluated), `policy_deny_agreed` (A2), `claim_unsupported`, `llm_only_support` (support
only from the LLM layer), `degrading_missing_info`, `conflict_resolved` (a resolved
conflict that outweighed no agent claim). The trace recomputes them and rejects a verdict
that hides or invents one ("verdict misses warning", "verdict lists unfounded warning").
Each warning gets a `warned_by` edge from the verdict to its subject.
- *Why:* ALLOW_WITH_WARNINGS is only honest if the warnings can't be edited away.
- *Instead of:* free-text warnings in the rationale.

**A6. `policy_not_evaluable` is a separate blocker code.** Before Phase 6, a rule that
could not be evaluated raised `policy_deny` or `policy_escalate`, the same codes as a
rule that failed. Now a NOT_EVALUABLE result with a DENY or ESCALATE effect raises
`policy_not_evaluable`, which escalates.
- *Why:* with BLOCK in the vocabulary, "we could not check the DTI" must not block like
  "the DTI is over the cap". The trace shows which of the two happened.
- *Instead of:* keeping the shared code and special-casing status in `decide_verdict`.

**A7. A forbidden rule with an ESCALATE effect still escalates; a policy ESCALATE still
escalates an ESCALATE proposal.** The level comes from the effect, not the proposal.
- *Why:* an ESCALATE effect is the pack author's way of saying "a person decides".
  Escalating an escalation is a no-op for the case, and the verdict stays consistent.
- *Instead of:* a further rule that drops `policy_escalate` when the agent already
  escalated (smaller verdicts, but one more special case to test and explain).

**A8. The rationale is a bounded template.** `VerdictEngine` (`verdict_rules@1.0.0`)
writes "Agent proposed approve; verdict BLOCK. Violates: ... Needs a person: ...
Warnings: ... Confidence 0.51 (uncalibrated; threshold 0.50).", with at most
`MAX_LISTED = 5` subjects per code ("and N more" after that).
- *Why:* the contract caps the rationale at 4000 characters, and an audit with 400 bad
  citations must still produce a trace. The full lists are in `blockers` and `warnings`.
- *Where:* `core/engine/stages/verdict.py`.

## B. Feedback

**B1. A BLOCK verdict is judged as `blocked`.** `DecisionCorrectness` gains `BLOCKED`,
and `verdict_correctness_fits()` says which judgement fits which verdict: BLOCK ->
blocked, ESCALATE -> escalated, an allowed action -> correct/false approve or deny, by the
proposed decision.
- *Why:* a blocked action never ran, so "false approve" makes no sense for it; whether
  the block was warranted is a separate question for the feedback phase.
- *Where:* `core/contracts/feedback.py`.

## C. The trace is assembled only from stored artifacts

**C1. Every stage's output is persisted as it is produced; the assembler reads only the
store.** (confirmed)
The pipeline first stores the audit's inputs (proposal, policy snapshot, component
versions, self-consistency record) at seq 0, then each stage's updated slots and its
`AuditStep`, as canonical JSON under a content hash (`ArtifactRecord`). It keeps the
hash of every record it wrote (a receipt). The `TraceAssembler` loads the run's records,
checks each one against its own hash and against the receipt, checks that the set of
slots matches what was written, re-validates each as its contract type, and only then
builds the trace.
- *Why:* "assembled only from stored artifacts" should be checkable, not a convention:
  a record changed, added or lost between writing and assembly fails the audit.
- *Instead of:* building the trace from the in-memory context (the store would be a copy
  nobody reads), or persisting only the finished trace.
- *Where:* `core/engine/artifacts.py`, `core/engine/pipeline.py`,
  `core/engine/stages/trace.py`; table `audit_artifacts`.

**C2. In-memory by default, SQLite when asked.** `default_pipeline(...,
artifacts=SqlArtifactStore(db))` keeps every run's records; without it each audit gets a
fresh in-memory store that is dropped when the audit ends.
- *Why:* tests and the SDK stay fast and side-effect free; a deployment passes a database.
- *Instead of:* always writing to SQLite.

**C3. Artifacts are a working record, not part of the hash chain.** The finished trace
is what the audit log covers (E).
- *Why:* the trace contains every artifact, so chaining both would add rows without
  adding protection.

## D. The plain-language summary

**D1. The summary is a separate, optional trace field written after the verdict.**
`AuditTrace.summary: AuditSummary | None`; `AuditedDecision` requires it. The assembler
builds the trace without it, summarizes that trace, and rebuilds the trace with the
summary, so the summary is validated against the final trace.
- *Why:* the summary explains; it never feeds the verdict. Old traces and hand-built test
  traces stay valid without one, while everything the pipeline returns carries one.
- *Instead of:* reusing `Verdict.rationale` (which the engine writes, before the
  confidence and trace checks have run) or making it required in every trace.

**D2. What a valid summary is (principle 9).** Checked by `AuditSummary` and
`summary_problems()`:
- the inline `[id]` citations are exactly `cited_ids`;
- every sentence cites at least one node;
- every cited ID is a node of this trace;
- it cites the verdict and every blocker subject that is a node;
- it names the verdict's code and no other verdict code (word-boundary match, so
  `ALLOW` inside `ALLOW_WITH_WARNINGS` doesn't count).
- *Instead of:* checking only that cited IDs exist (a summary could then leave out the
  blocker that matters, or name the wrong verdict).

**D3. The template summarizer is the default and the fallback.** `TemplateSummarizer`
(`template_summary@1.0.0`) writes one sentence for the verdict, one per kind of blocker
and warning, and one for confidence, and always passes D2. Warning lists over
`MAX_WARNING_CITES = 8` are cut ("and N more"); blocker subjects never are, because the
summary must cite them all. Unresolved references are named without brackets: they are
not nodes.
- *Why:* there is no API key yet, and the summary must never be missing.

**D4. The LLM summarizer is all-or-nothing.** `LLMSummarizer` sends a digest of the
auditor's findings (with IDs, a `must_cite` list, no agent free text and no run
metadata) and expects `{"summary": "<text>"}`. Any problem (malformed JSON, an abstain,
an uncited sentence, an unknown ID, a missing required citation, a wrong verdict code)
discards the whole answer; the template is used and `fallback_reason` records why.
- *Why:* repairing an LLM answer (dropping a bad sentence) would make the auditor the
  author of what remains. Leaving run metadata out keeps the request identical on
  replay, so it hits the cache.
- *Instead of:* sentence-level filtering, or retrying with feedback (non-deterministic
  and slower).
- *Where:* `core/explain/llm.py`; `MockLLM(key_tag="proposal")` scripts answers in tests.

**D5. The summarizer is a component version.** `ComponentVersions.summarizer` records
the tag, e.g. `llm_summary@1.0.0+mock:mock-llm-1@audit_summary_v1+template_summary@1.0.0`.
That is longer than a `Version` (64 characters), so the field allows up to 256
non-space characters.
- *Why:* changing the model or the prompt changes the trace, so replay must know.

## E. The hash-chained audit log

**E1. One log entry per stored trace and per outcome, written in the same transaction.**
`audit_log(seq, kind, ref_id, payload_hash, prev_hash, entry_hash, recorded_at)`.
`payload_hash` is the SHA-256 of the record's exact stored bytes; `prev_hash` is the
previous entry's hash (`sha256:0…0` for the first); `entry_hash` covers all six other
fields as canonical JSON.
- *Why:* a record can't exist without its entry, or an entry without its record, unless
  someone edits the file.
- *Instead of:* a separate log file (two things to keep in step), or a Merkle tree
  (useful for proving one entry to a third party, not needed yet).
- *Where:* `core/ledger/log.py`, `GraphRepository.save` / `add_outcome`.

**E2. Triggers refuse UPDATE and DELETE on `audit_log`, `traces` and `outcomes`.**
- *Why:* defence in depth against mistakes. They don't stop an attacker with the file,
  so `verify_log` never relies on them; the tamper tests drop them first.

**E3. `verify_log` checks everything from the bytes, and never raises on tampering.**
Contiguous `seq`; every `prev_hash` link; every `entry_hash`; every payload against its
stored row; each trace and outcome logged exactly once; no stored row without an entry;
each logged trace and outcome re-validates; optionally, an anchor (`expect_head`) must
still be in the chain. The report gives every error and the first bad `seq`.
- *Why:* a verifier that stops at the first error hides the extent of the damage.

**E4. An anchor catches truncation, and nothing else can.** Deleting the newest entries
together with their records leaves a valid, shorter chain. `verify --expect-head H`
fails if `H` is no longer in the chain. The anchor may be any earlier head, so the log
can keep growing.
- *Why:* this is inherent to a hash chain kept in one place; the honest answer is to say
  so and make the anchor easy to use.

## F. Replay

**F1. A replay re-runs the audit from the trace and compares replay views.** Inputs:
the proposal (embedded), the recorded self-consistency (`audit(...,
consistency=...)`), and an evidence store rebuilt from the sources and evidence the
trace embeds (or the live store, to detect a changed case file). The caller supplies a
pipeline; the replay first compares its `component_versions` with the trace's and stops
with VERSION_MISMATCH if any differ. LLM calls answer only from the cache
(`replay_only_llm`); a miss is a FAILED replay, never a new call.
- *Statuses:* IDENTICAL, DIVERGED (first divergent stage in pipeline order and up to 20
  differing JSON paths), VERSION_MISMATCH (which fields), FAILED (the error).
- *Instead of:* replaying from stored artifacts (that only proves the store is intact;
  the log already does), or comparing whole traces (run metadata always differs,
  ADR-010).
- *Where:* `core/replay/replay.py`.

**F2. The CLI rebuilds the auditor from the shipped plugins by version.** `python -m cli
replay` picks the policy and verification registries, the source priors whose version
matches, and replay-only LLMs over the database's LLM cache. A component it can't match
is left at its default, and the replay reports the mismatch instead of guessing.
- *Where:* `cli/catalog.py`, `cli/main.py`. Exit codes: 0 OK / identical, 1 otherwise,
  2 usage error (e.g. no database file; the CLI never creates one).

## G. API and integration

**G1. `create_app(pipeline, repository=...)` stores and logs every audit before
answering** and adds `GET /traces/{id}` (404 unknown, 500 if the stored trace no longer
validates) and `GET /log/verify`. Without a repository the API is unchanged.
- *Why:* a caller should never hold a verdict the log doesn't have.

**G2. `cli` is a new top-level package** that may import `core` and `plugins` (enforced
by `tests/test_architecture.py`), so the core stays free of plugin knowledge.

---

## Known weaknesses

- **Truncation is only caught with an anchor** (E4). Nothing keeps one automatically yet.
- **Concurrent writers.** Two processes appending at once both read the same last entry;
  the unique `entry_hash` / primary key makes the second insert fail, so the record is
  not saved. That fails safe but is not handled (no retry).
- **No API key:** every summary in the demos is the template. The LLM path is tested with
  scripted MockLLM answers only.
- **The summary check is about citations, not truth.** A summary that cites the right
  nodes can still describe them wrongly; only the verdict code and the required
  citations are checked.
- **The escalation threshold of the stages is not versioned.** `default_stages(0.99)`
  has the same component versions as the default. Replay catches the difference
  (DIVERGED at `assess_confidence`, tested), but VERSION_MISMATCH does not.
- **Forbidden rules are recognised by non-empty `subject_ids`** (A2), a structural
  convention rather than a declared rule kind on the result.
- **Replay of a whole store is sequential** and re-runs every stage; fine for demos,
  slow for large logs.
