# Phase 7 decisions: outcomes and learning

Every design choice made while building Phase 7, with the reason behind it and the main
alternative that was rejected. The short, durable versions are ADR-037 to ADR-040 in
[DECISIONS.md](DECISIONS.md). All choices were made during the build (no planning
round); the evidence for the acceptance criteria is the generated
[longitudinal report](reports/phase7_learning.md).

Each entry gives the **decision**, **why**, what it was chosen **instead of**, and
**where** it lives. Section F lists the statistical limits plainly.

---

## A. Outcomes in

**A1. An outcome adapter reads a domain payload and judges the proposal.**
`OutcomeAdapter.outcome(report, trace) -> Outcome` and `judge(trace, outcome) -> bool | None`
("was the *proposed* decision right?"). Two adapters ship: `loan_repayment`
(`{defaulted, revealed_facts}`: an approval is right if the loan did not default, a
denial if it would have) and the domain-agnostic `revealed_decision`
(`{correct_decision, revealed_facts}`), usable by any domain.
- *Why:* the core must not know what "default" means (domain-agnostic core); the
  judgement is the only domain-specific step, so it is the only thing an adapter does.
- *Instead of:* callers posting a ready-made `correct: true` flag. That hides the
  judgement rule from the audit and lets every client invent its own.
- *Where:* `core/feedback/adapter.py`, `plugins/outcomes/`.

**A2. An escalation proposal is not judged** (`judge` returns None). Its outcome still
updates source reliability, but it is not a calibration point.
- *Why:* confidence is "P(the proposed decision is right)". "Escalate" hands the case to
  a person; whether the case later defaulted does not say whether escalating was right.
- *Instead of:* scoring escalations as right when the case went badly, which would make
  "always escalate" look perfectly calibrated.

**A3. One outcome per audit.** The outcome ID is content-derived from
`(trace_id, adapter)`; a second report about the same audit gets **409**. A crash between
storing the outcome and learning from it can be retried with the same report (the
repository's `add_outcome` is idempotent for identical content).
- *Why:* learning from the same case twice would double-count it.
- *Instead of:* accepting corrections as new outcomes. Corrections are deferred (they
  need an "outcome superseded" record and a way to reverse learned updates).

**A4. `POST /outcome` takes an `OutcomeReport`** (`trace_id`, `adapter`, `payload`,
`observed_at`, `reported_by`) and answers with a `FeedbackResult` (the stored outcome,
the feedback record, the ledger entries it caused, the registry and calibration model
now in force). 404 unknown trace, 409 duplicate, 422 bad adapter, payload or a mismatch
with the trace (`validate_feedback`). Read-only `GET /learning/ledger`,
`/learning/reliability`, `/learning/calibration`.
- *Where:* `api/app.py` (enabled with `create_app(..., learning=LearningLoop(...))`).

**A5. The feedback record keeps predicted next to actual.** `FeedbackRecord` stores the
proposed decision, the verdict, the audit's raw score, `proposal_correct`, the source
checks, and the **calibrated probability of the model fitted before this outcome
arrived**, with that model's version.
- *Why:* this is the prequential ("predict, then observe") record. Every calibration
  number in the report is computed from these, so the calibrator is never scored on
  data it was fitted on.
- *Instead of:* recomputing calibrated values afterwards with the final model, which
  would report in-sample error and flatter the method.
- *Where:* `core/contracts/learning.py`, `core/feedback/loop.py`.

## B. Source reliability

**B1. Revealed facts are checked against the auditor's own per-source observations**,
using the domain's verification pack comparison (types, units, tolerances, aliases).
One check per (source, field). Not checked: derived observations (an error there
belongs to its inputs), agent claims (the agent is not a source), and comparisons code
cannot decide (free text): no update beats a guessed one.
- *Why:* reuses exactly the comparison the auditor already trusts for verification;
  a source is judged by what the auditor read from it, not by what the agent said.
- *Instead of:* attributing a wrong *decision* to the sources it cited. A wrong decision
  can come from the policy, the agent or bad luck; a wrong *fact* is the source's.
- *Where:* `core/feedback/checks.py`.

**B2. Reliability is a Beta posterior: the hand-set prior plus discounted counts.**
`BetaState = (prior, correct, wrong, checks)`; posterior
`Beta(alpha0 + correct, beta0 + wrong)`. The counts are kept apart from the prior, so the
prior is never counted twice, and the registry the auditor uses is the base registry
with each learned type replaced by its posterior.
- *Why:* conjugate, transparent, and it starts exactly at the existing priors (ADR-016):
  with no outcomes, audits are unchanged and keep the same `source_priors` version.
- *Instead of:* a logistic model over source features: more power, but opaque, and
  nothing in the case files needs it yet.
- *Where:* `core/contracts/learning.py` (`BetaState`), `core/feedback/loop.py`
  (`learned_registry`).

**B3. Exponential forgetting, discount 0.98 per check.** Before each check the counts
are multiplied by 0.98. The effective memory is about 1 / (1 - 0.98) = 50 checks, so
the learned evidence never outweighs the prior by more than ~50 pseudo-observations.
- *Why:* the brief asks for a *degrading* source to be caught. Plain accumulation
  averages the whole history: after 400 good checks, 400 bad ones only bring a source to
  ~50%, and slowly. With forgetting the posterior tracks the recent error rate (the
  bureau falls from 0.975 to ~0.61 in the run).
- *Instead of:* a sliding window of raw counts (a cliff when old checks drop out) or a
  change-point detector (more machinery, a threshold to tune).
- *Cost:* the posterior can never be more certain than ~50 checks' worth, even for a
  source that has been perfect for years. A deliberate trade of precision for
  responsiveness; the discount is a setting (`LearningSettings.discount`).

**B4. Every update publishes a new registry snapshot.** The registry is versioned by
content hash and saved to the audit database; audits record the version they used. The
replay catalog finds shipped priors files first and stored snapshots next, so audits made
under learned reliability replay identically (the demo replays two of them).
- *Where:* `cli/catalog.py` (`priors_for`), `core/evidence/reliability.py` (unchanged).

**B5. The API rebuilds the pipeline when the registry changes**
(`AuditPipeline.with_reliability`), so new audits use what has been learned, and
conflicts are weighed with it too.
- *Instead of:* mutating the pipeline in place, which would make one pipeline object
  produce audits with different `component_versions`.

## C. Calibration

**C1. What is calibrated:** the trace's raw score (`ConfidenceBreakdown.overall`) against
`proposal_correct`. The calibrated probability is attached to the `AuditedDecision`
(`calibrated_confidence`) **outside the trace**, and the verdict gate still uses the raw
score against the policy pack's threshold.
- *Why:* the trace must stay recomputable from its own records (the trace rejects a
  confidence that claims to be calibrated). Moving the gate to the calibrated value
  would need the calibrator inside the trace, and a threshold re-chosen on the
  probability scale; that is a policy decision, deferred.
- *Instead of:* rewriting `overall` in place after the fact (breaks replay) or gating on
  an uncalibrated-then-calibrated mix.
- *Where:* `core/contracts/audited.py`, `core/feedback/loop.py` (`calibrate`).

**C2. Rolling window of the 300 most recent judged outcomes; refit every 10.**
- *Why:* the score's meaning changes when the reliability it is built from changes
  (B3), so old score/outcome pairs go stale. 300 points give isotonic regression enough
  data for a handful of steps, and still adapt within a few hundred cases.
- *Instead of:* all history (never adapts to drift) or refitting after every outcome
  (identical results within noise, 10x the ledger entries).

**C3. Minimum-sample guards: no model below 30 judged outcomes, or below 5 right and 5
wrong.** Then the model's method is `none`, nothing is shown as a probability, and the
raw score stays labelled uncalibrated.
- *Why:* principle 7. With fewer points, any curve is mostly noise; with one class
  absent, there is nothing to calibrate against.

**C4. Platt scaling below 150 points, isotonic from 150.** Platt fits
`sigmoid(a * logit(score) + b)` (two parameters) with Platt's smoothed targets
(`(N+ + 1)/(N+ + 2)`, `1/(N- + 2)`), so a separable window cannot drive the parameters
to infinity. Isotonic is pool-adjacent-violators with linear interpolation between knots.
- *Why:* Platt is stable on small samples but can only bend the score along one
  sigmoid; isotonic fits any monotone shape but overfits small samples. The switch
  point follows the usual guidance that isotonic needs a few hundred points.
- *Instead of:* one method throughout, or choosing by cross-validation on every refit
  (noisy at these sizes, and harder to explain).

**C5. Shrinkage toward the base rate:** `p = w * f(raw) + (1 - w) * base`,
`w = n / (n + 20)`, base = `(positives + 1) / (n + 2)`.
- *Why:* on a small window the fitted curve is noisy; shrinking pulls it toward "the
  average outcome", the safest single number. A mix of a monotone curve and a constant
  stays monotone, so the score's ranking is preserved. At n = 300, w = 0.94.
- *Instead of:* per-bin shrinkage of the isotonic steps (can break monotonicity) or no
  shrinkage (overconfident first fits).

**C6. Pure-Python fitting with fixed iteration rules and 6-decimal rounding**, instead
of scikit-learn.
- *Why:* a ledger entry stores its training window and is **re-fitted when loaded**
  (D2); that needs a fit that is a pure, dependency-free function and gives the same
  digits on every platform and library version. Both algorithms are ~40 lines each and
  unit-tested (monotonicity, pooling, separable data, equal scores).
- *Instead of:* `sklearn` `IsotonicRegression` / `LogisticRegression`: well tested, but
  a heavy dependency whose results can shift between versions, which would turn
  library upgrades into "tampered ledger" errors.
- A Platt detail found while profiling: with every score equal, only the tiny ridge
  curves one direction, so a step-size stopping rule never fired; a gradient-norm stop
  was added (same answer, 200x faster).

**C7. Error measures:** expected calibration error (10 equal-width bins) and the Brier
score, per block of 100 cases, for both the raw score (read as if it were a probability)
and the **shown** confidence (calibrated when a model is active, else the raw score).
- *Where:* `core/contracts/calibration.py`, `demos/phase7_learning.py`.

## D. The learning ledger

**D1. Every update is a `LedgerEntry`:** `seq`, `kind` (`source_reliability` or
`calibration`), `subject` (source type or `confidence`), `triggered_by` (the outcome IDs
that caused it), and a typed before/after payload: a `ReliabilityUpdate` (Beta state
before and after, the checks, registry versions around it) or a `CalibrationUpdate`
(previous and new model, the training window, ECE of raw / previous / new model on it).
- *Why:* "what was learned, from what, and what it replaced" is answerable from one
  table, and the current state is just the latest entry per subject. There is no
  second, mutable copy of the learned state to drift from the ledger.

**D2. Entries are recomputed on load.** A reliability update must equal its "before"
plus its checks under its discount; a calibration update must equal a refit of its
training window, and its ECE values must recompute.
- *Why:* principle 2, applied to learning: the ledger cannot claim an update its own
  inputs do not produce.
- *Cost:* a calibration entry stores up to 300 training points (~20 KB of JSON).

**D3. Feedback records and ledger entries are append-only and in the hash-chained audit
log** (new log kinds `feedback` and `learning`), written in one transaction per outcome.
`verify_log` re-validates them (so re-runs the recomputation) and also checks that the
feedback table's lookup columns, which select calibration windows, agree with the hashed
JSON.
- *Where:* `core/storage/schema.py`, `core/ledger/log.py`.

**D4. One loop per database; writes are serialized with a lock.** State reads are cached
by the ledger's highest seq, so another writer is noticed, but concurrent writers from
two processes are not supported.

## E. The longitudinal run (acceptance evidence)

**E1. A simulator with hidden ground truth** (`simulator/loan_world.py`): true income,
debt and score; a default probability logistic in true DTI and score; three sources with
their own error processes; the bureau's feed goes stale at case 400 (debt understated
60% of the time, score stale 40%). Each case is drawn from its own seeded RNG.
- The driver (`demos/phase7_learning.py`) is the only code that sees the truth: it
  builds case files from what the sources *report* and reveals the truth only as an
  outcome, after the decision. The auditor side cannot import the simulator
  (architecture test).

**E2. The acceptance checks were fixed before looking at the numbers:** shown ECE in
the last block below the first block and below the raw score's last block; the
calibrator goes none -> Platt -> isotonic; the bureau falls by at least 0.1 after it
degrades while every other source moves less than half as much; the log verifies; audits
made under learned reliability replay identically. They pass on the full 800-case run and
on a shorter 300-case run (bureau degrading at 150) used by the default test suite.

**E3. The committed report is regenerated by a test** (`pytest -m slow`, ~4 minutes, run
by CI as a separate step), so its numbers cannot be edited by hand. CSVs are compared to
1e-5 so that a last-bit libm difference between platforms is not mistaken for a change.

## F. Statistical limits (read before trusting the numbers)

1. **Synthetic world.** The error processes and the default model are invented. The run
   shows the machinery behaves as designed; it says nothing about real lending data.
2. **Selective labels.** Real lenders never see whether a *denied* applicant would have
   defaulted. The simulator reveals counterfactual outcomes for every case; a real
   deployment would only get outcomes for executed approvals, which biases both the
   calibration window and the judged share. Not corrected for (no inverse-propensity
   weighting); deferred.
3. **ECE is noisy at these sizes.** On 100 cases with 10 bins, even a perfectly
   calibrated predictor shows an ECE of several hundredths. Block-to-block differences
   below ~0.05 mean nothing; the claim is only the trend.
4. **Calibration lags drift by up to a window.** After the bureau degrades, the window
   still holds pre-drift points; the shown ECE rises (0.10 -> 0.13 in the run) before it
   falls. A shorter window adapts faster but fits worse.
5. **The raw score can move against accuracy.** In the run, the degraded bureau makes
   the agent approve more, approvals are right more often than denials in this world,
   so the share of right proposals *rises* while the raw score *falls*. The calibrator
   corrects for this; the raw score alone cannot. This is why the raw score is never
   shown as a probability.
6. **Calibration fixes reliability, not resolution.** Over the last 300 cases the
   calibrated probabilities span only 0.78 to 0.84: they are honest about the share of
   right proposals, but the raw score barely separates right from wrong decisions in
   this world (its highest bin, 0.86, is right *less* often than its middle bins, and an
   isotonic map cannot invert that; it flattens it). Better confidence components, not
   better calibration, are what would raise resolution. Brier scores improve far less
   than ECE for this reason.
7. **Reliability is per source type, not per source instance or per field.** A bureau
   that is wrong only on debt is averaged with its correct scores. Per-field reliability
   is a straightforward extension (key the Beta state by `(source_type, field)`).
8. **Forgetting caps certainty** at ~50 checks (B3), and the discount, window, guards
   and shrinkage are hand-set, not fitted. They are recorded in every ledger entry, so
   any change is visible.
9. **Calibration is global**, not per domain or per agent: one deployment learns one
   map. With several domains or agents behind one loop, a per-(task kind, agent) window
   is needed; deferred.
10. **The gate still uses the raw score** (C1), so the escalation threshold is on the
   uncalibrated scale.

## G. Deferred

- Outcome corrections / superseded outcomes and reversing their updates (A3).
- Gating on the calibrated probability (C1, F10); per-domain / per-agent calibration (F9).
- Selection-bias correction for one-sided outcomes (F2).
- Agent reliability (`ConfidenceBreakdown.agent_reliability`) and **error attribution**
  (deliverable 6): the contracts exist, the logic is the next phase.
- SDK helper for reporting outcomes (REST only for now).
