# Phase 9 decisions: three demo agents in three domains

Every design choice made while building Phase 9, with the reason behind it and the main
alternative that was rejected. The short, durable versions are ADR-045 and ADR-046 in
[DECISIONS.md](DECISIONS.md). The evidence is the generated
[domains report](reports/phase9_domains.md).

Each entry gives the **decision**, **why**, what it was chosen **instead of**, and
**where** it lives. Section F lists what the first full run got wrong and what was
changed; section G lists the limits.

---

## A. The domains

**A1. The brief's three examples: refund approval, code-change review, RAG Q&A.**
`refund_request`, `code_change_review` and `support_answer` join the loan domain.
- *Why:* they are as far from lending and from each other as three small domains can
  be: a customer-service decision with an interested party in the evidence, an
  engineering gate fed by tool outputs, and a retrieval-augmented answer whose content
  is the decision.
- *Instead of:* counting loans and expenses as two of the three. Expenses have no
  simulated world, and reusing the domain the core grew up with would prove less.

**A2. Each domain stresses a different part of the auditor.**
- Refund: a self-reported source that lies (the customer's form) against a system of
  record (the carrier), so conflicts and their resolution by learned reliability
  decide cases.
- Code review: tool outputs (CI, static analysis), a derivation (lines changed = added +
  deleted), an author's self-report that is usually stale, and material facts
  (migrations, secrets, high findings) that an agent must not leave out.
- Support: text passages from a retriever, an entity field, partial feedback (65% of
  answers are ever judged), and correctness that depends on what the answer says.

**A3. One correct agent and one buggy canary per domain.** Every 5th case goes to the
canary (deterministic by case index). The canaries' bugs: trusting the interested
party (customer, PR author, forum), leaving a material fact out of their claims, and
using a forbidden tool. The correct agents are reasonable, not optimal; they are also
the reference agents in simulator-truth attribution.
- *Why:* a canary next to a stable version is how agents are rolled out, and it gives
  the attribution agent errors to find in every domain. Bugs are deterministic so the
  agent can be re-run on counterfactual evidence (the `AgentReplayer` contract).
- *Instead of:* random agent errors, which a re-run could not reproduce.
- *Where:* `demos/phase9/{refund,code_review,support_qa}.py`.

## B. The plugin boundary

**B1. Six plugin files per domain, in the existing per-kind directories.** An evidence
(case-file) adapter, a verification pack, a policy pack, source priors, an outcome
adapter and attribution settings. They go where every loader already looks
(`plugins/policy_packs/*.yaml`, ...), so the API, the CLI catalog, replay and
attribution pick them up with no changes.
- *Instead of:* a `plugins/<domain>/` package per domain. Tidier to browse, but every
  loader globs one directory per plugin kind; moving them would have meant changing
  the loaders for no gain in generality.

**B2. Case-file adapters on top of the four format adapters; no new format adapter.**
`RefundCaseAdapter`, `CodeReviewCaseAdapter` and `SupportCaseAdapter` know which
records a case comes with and what each source type is called; the format adapters
(DB row, API response, tool output, text) do the parsing and the span provenance.
- *Why:* the formats were already covered. That the existing four sufficed is itself
  a generality result worth recording; a real integration would write exactly these
  thin modules.
- *Instead of:* new format adapters (e.g. JUnit XML for CI), which no domain needed.
- *Where:* `plugins/adapters/*_case.py`.

**B3. The simulator emits plain records; only `demos/` wires them to plugins.** World
cases return dicts and text as the systems would hand them over (`order_row()`,
`ci_output()`, `manual_passage()`), plus the hidden truth. The dependency rules are
unchanged: nothing on the auditor side imports `simulator/` (ADR-001).

**B4. Outcome adapters are registered in `default_outcome_adapters()`.** So
`POST /outcome` and `python -m cli attribute` accept the new domains' outcomes with no
changes; a test runs the CLI's `verify`, `replay` and `attribute` on Phase 9
databases.

**B5. Rule IDs are namespaced by pack, and YAML booleans are quoted.** The policy-pack
loader refused `rule_review.*` in pack `code_review` (it must be `rule_code_review.*`),
and the verification-pack loader refused bare `yes`/`no` in a boolean vocabulary (YAML
1.1 reads them as booleans). Both are the loaders doing their job; the packs were fixed.

## C. One pipeline, three deployments

**C1. One `AuditPipeline` for all three task kinds.** Built once by `default_pipeline`
with every shipped policy and verification pack (selected per task kind) and one shared,
case-scoped evidence store. The three streams are interleaved on one simulated clock.
Acceptance check 1 confirms every deployment used the same stage objects and auditor
version, and each domain's traces name that domain's packs.
- *Instead of:* three pipelines, one per domain, which would show the code is shared but
  not that one auditor serves several domains.

**C2. Each domain is its own deployment: audit database, log, learning loop.** A
deployment's pipeline is the shared one with the reliability it has learned swapped in
(`with_reliability`).
- *Why:* the learning loop keeps one calibrator per deployment, not one per task kind.
  Three domains in one deployment would pool calibration across them (source
  reliability would be fine, as source types are namespaced). Separate deployments are
  also how separate teams would run it.
- *Instead of:* one database for everything, which would need calibration keyed by task
  kind: a core change no domain needed, recorded as a limit (G2), not built.

## D. Worlds and delayed outcomes

**D1. Outcomes arrive through a priority queue on the simulated clock.** Each case
draws its reveal delay; before each new audit, every outcome due by then is recorded
(in due order, across domains); after the last case the queue is drained. Delays:
refunds 30 to 90 days (every case), code changes 1 to 14 days for bad ones and 14 to
21 for good ones (every case), support answers 1 to 30 days for 65% of them. So the
auditor works with up to ~50 outcomes outstanding, and learns about a degraded source
only weeks after it degrades.
- *Instead of:* revealing each outcome right after its audit (Phases 7 and 8), which
  hides the lag a real deployment has.

**D2. `p_correct` is the probability given every true fact.** As in the loan worlds:
the probability that a decision is right given what a perfect investigation would
establish (true delivery and refund history; the clean test re-run, secrets, size and
coverage; the true warranty). What remains is noise no evidence could remove: an
honest refund that turns out unfounded, a defect no test catches.
- *Instead of:* certainty from the hidden label (e.g. "defective"), which would make
  every uncaught defect somebody's fault.

**D3. One source per domain degrades at the midpoint.** The carrier starts marking half
the lost parcels delivered; a broken CI runner makes 35% of runs wrong; a catalog
migration resets 40% of warranties to 12 months. Each is checked by the revealed
facts, so learning can see it.

## E. The core change: judging a proposal by its content

**E1. Found.** The attribution engine judged a counterfactual proposal (a re-run or
reference agent's) by its decision alone: the audited proposal's decision got the
audited proposal's recorded judgement. That holds for loans, refunds and merges, where
right and wrong follow from approve or deny. It does not hold for an answer: re-run on
a corrected manual, the support agent still proposes "approve" (send the answer), but
now with the right warranty. Probe (in `tests/demos/test_phase9.py`): an outdated
manual, no other source, the correct agent sends a wrong warranty. Before the change,
the proposal's error was attributed 100% to IRREDUCIBLE_NOISE; the re-run on the
corrected manual was scored wrong because it was still "approve".

**E2. The fix: an optional `ContentJudge.judge_proposal(proposal, outcome)` on outcome
adapters.** The engine judges the audited proposal by its recorded judgement, and any
other proposal by `judge_proposal` if the adapter has one, else exactly as before.
`AnswerFeedbackAdapter` implements it (the answer's claims on the answered fields
against the revealed facts) and returns None from `judge_decision`, since a bare
"approve" is neither right nor wrong. After the change, the probe's proposal error is
BAD_EVIDENCE on `kb.manual`.
- *Why this is an abstraction fix, not domain code:* the core still knows nothing about
  answers or warranties; it learned that correctness may depend on the proposal's
  content, which any content-bearing action (a drafted email, a generated config) shares.
- *Backward compatible:* adapters without the method behave identically, so the loan
  and expense results cannot move; the slow test that regenerates the Phase 8 report
  and compares it byte for byte still passes.
- *Instead of:* (a) bending the demo: framing support as a yes/no question, or having
  `judge_decision` return the audited answer's judgement, which is exactly the wrong
  answer the fix removes ("fix the abstraction, not the demo"); (b) making the method
  mandatory in `OutcomeAdapter`, which would break every adapter for a need only some
  domains have; (c) new `Decision` values carrying the answer, which would mix the gate
  vocabulary with the action's content.
- *Where:* `core/feedback/adapter.py` (`ContentJudge`), `core/attribution/engine.py`
  (`_Case.judge`), `plugins/outcomes/support_qa.py`. In `core/`: 3 files, 52 lines
  added and 6 removed, most of them docstrings and the package's export list; no domain
  word appears in `core/` (a test checks).

**E2. Outside `core/`, two kinds of existing test had assumed only two domains.** Tests
that listed the shipped packs (`tests/policy/test_pack.py`,
`tests/verification/test_pack.py`) now name all five. The Phase 3 claim-verification
eval printed the version of every pack on disk, so adding a pack changed its committed
report although no number in it moved. It now prints the versions of the packs that
audited its cases (`evals/claim_verification/run.py`), and the committed report is
unchanged.
- *Instead of:* regenerating the Phase 3 report with five pack versions, which would
  name packs it never used and change again with every new domain.

## F. Acceptance and the first full run

**F1. Pre-registered acceptance criteria** (fixed before the first full run; checked by
`demos.phase9_domains.mismatches()`, the run exits non-zero if any fails):

1. **One pipeline.** A single `AuditPipeline`, built once from the shipped plugin
   directories, audits all three task kinds. Every deployment's pipeline shares its stage
   objects, every trace names the same auditor version, and each domain's traces name
   that domain's policy and verification pack.
2. **All four verdicts** (ALLOW, ALLOW_WITH_WARNINGS, ESCALATE_TO_HUMAN, BLOCK) occur
   in each domain.
3. **The auditor adds value** in each domain: realized regret with the auditor is lower
   than if every judged proposal had executed unaudited.
4. **Learning under delayed outcomes**, in each domain: the degrading source's learned
   reliability falls by at least 0.1 between the arrival of its first post-degradation
   outcome and the end of the run, while every other source type with checks moves less
   than half as much.
5. **Integrity**: each domain's audit log verifies, and sampled audits (every 25th and
   the last) replay IDENTICAL through `cli.catalog.pipeline_for` (the CLI's catalog of
   shipped plugins).
6. **Attribution runs on every domain**: every judged audit with regret or a wrong
   proposal is attributed in `simulator_truth` and in `production` mode, none skipped.

**F2. What the first full run got wrong, and what changed.** The criteria were not
changed; the worlds and the driver were.
- *CI did not really degrade.* As first written, the CI bug reported a green run for
  45% of changes whose tests fail. Only ~9% of changes have failing tests, so CI's
  error rate went from ~4% to ~6%, and its learned reliability fell 0.002. No learner
  should notice that. The degradation became a broken runner that makes 35% of runs
  wrong in either direction.
- *The catalog's errors were diluted.* Outcomes revealed both the warranty and the
  recall flag, and the catalog was checked on both; the recall flag is never wrong, so
  every degraded warranty came with a correct recall check, halving the error rate per
  check (reliability fell 0.085, and the manual's sampling noise, 0.046, exceeded half
  of it). Customers do not learn recall status, so outcomes now reveal the warranty only.
  The underlying limit (reliability is per source type, not per field) is recorded in G3.
- *BLOCK was a one- or two-case event* in refunds and support. The canaries' forbidden
  paths were made more frequent (paying refunds under 50 EUR instead of 30; searching
  the web whenever no manual was retrieved).
- *Attribution "skipped" support audits.* The driver passed every audit with an
  outcome, including questions the agent itself escalated, which no outcome judges. It
  now passes the judged audits, as criterion 6 says.

With these changes the full run passes every criterion (see the report).

## G. Limits

1. **Made-up worlds.** The error rates, delays and agent bugs were set by hand, and two
   were changed after the first run (F2). The run shows that the plugin boundary holds
   and the machinery works across domains, not how any real refund desk, CI system or
   support bot behaves.
2. **Calibration is per deployment, not per task kind.** One deployment serving several
   domains would pool calibration across them (C2).
3. **Reliability is per source type, not per field.** A source that is right about one
   field and wrong about another learns one blended number (F2, the catalog).
4. **Selective labels are not simulated.** Denied refunds and held-back changes get
   outcomes because the simulator knows the counterfactual; a real deployment mostly
   would not.
5. **Feedback is not a random sample.** Support answers are judged only when the
   customer comes back.
6. **Only structured claims are checked.** The support answer's free text is its
   rationale; checking it would need the LLM verifier (Layer 2), which runs only with a
   model (MockLLM abstains).
7. **Attribution semantics carry over from Phase 8.** When another source already
   stated the truth and the auditor resolved the conflict the wrong way, the cause is
   UNRESOLVED_CONFLICT, not BAD_EVIDENCE; so the degrading source is rarely the top
   BAD_EVIDENCE source even where it caused the errors (refunds: the customer's form
   usually contradicts the carrier).
