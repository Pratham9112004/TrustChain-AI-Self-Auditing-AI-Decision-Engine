# Phase 5 decisions: confidence

Every design choice made while building Phase 5, with the reason behind it and the main
alternative that was rejected. The short, durable versions are ADR-029 to ADR-031 in
[DECISIONS.md](DECISIONS.md); this note is the complete log, including the small calls
that don't merit an ADR.

Each entry gives the **decision**, **why**, what it was chosen **instead of**, and
**where** it lives.

---

## A. What the number means

**A1. `overall` is a score in [0, 1], labelled `uncalibrated`. It is not a probability.**
`ConfidenceBreakdown` gains `calibration` (`uncalibrated` | `calibrated`) and
`calibration_model` (named exactly when calibrated), plus an `is_probability` property
that only a calibrated breakdown satisfies. Every Phase 5 breakdown is uncalibrated, and
the trace rejects an `evidence_product_v1` breakdown that claims otherwise.
- *Why:* principle 7. The target is still "the probability that the proposed decision
  is correct", but until outcomes map scores onto observed frequencies, the number can
  only rank proposals. The label travels with the number into every trace, the verdict
  rationale ("Confidence 0.87 (uncalibrated; threshold 0.50)"), the step summary and
  the demo output, so no consumer can mistake it for a probability.
- *Instead of:* a free-text note in the docs (consumers of the JSON never see it), or
  renaming `overall` (the contract already defines it as the quantity to calibrate).
- *Where:* `core/contracts/assessment.py`.

**A2. Confidence is epistemic only: how well the proposal is grounded. Policy gates are
not part of it.**
A policy DENY or ESCALATE already blocks through the blockers (ADR-007), so it does not
also lower confidence. Only soft-rule FLAGs count (C6), because a flag blocks nothing
and ADR-008 promised that flags lower confidence.
- *Why:* keeps the two mechanisms independent. A blocker says "may not", and confidence
  says "how sure". Folding blockers into the score would count them twice and blur what
  calibration later measures.
- *Instead of:* a score that also drops for every blocking finding.

## B. The combination formula

**B1. `overall = prod(value_i ** weight_i)`, a weighted product (method
`evidence_product_v1`).**
- *Why:*
  - **Neutral is neutral.** A component at 1.0 (no doubt from that angle) changes
    nothing, so adding an optional component, such as agreement with unanimous samples,
    never moves the score.
  - **Doubts compound.** Half the claims unsupported *and* an unresolved conflict
    should score lower than either alone.
  - **Non-compensatory.** A zero (no supported claim) can't be averaged away by a
    perfect completeness score.
  - **Monotone.** Every component moves the overall in its own direction, which is the
    acceptance criterion.
  - **Transparent.** One line of arithmetic that a reviewer can redo from the trace.
- *Instead of:*
  - *Weighted arithmetic mean:* compensatory. A proposal with zero support but complete
    data scores mid-range.
  - *Normalised weighted geometric mean* (`prod(v^(w/sum w))`): a neutral component
    still dilutes the others, so whether agreement was measured would change the score
    even when the agent agreed with itself.
  - *Minimum:* only the worst component moves the score, so the other components
    couldn't be shown to matter, and two independent doubts score the same as one.
  - *Logistic regression or another learned model:* it needs labelled outcomes. That
    is what calibration (Phase 7) will fit, on top of these components.
  - *Bayesian network or noisy-OR over components:* it needs conditional probabilities
    we don't have, so we would be inventing numbers and presenting them as a model.
- *Where:* `combine()` in `core/contracts/confidence.py`.

**B2. Weights are exponents, set per domain in the policy pack; defaults: claim support
1, source reliability 0.5, agreement 1, conflict 1, completeness 1, policy flags 0.5.**
- *Why:* an exponent says how much of a doubt to count: 0.5 takes the square root, 0
  records the component without counting it. Source reliability counts half because it
  rests entirely on hand-set priors, which the conflict weighting already uses. Flags
  count half because they are soft by definition. All of these values are hand-set and
  uncalibrated, and Phase 7 can fit them.
- *Instead of:* equal weights everywhere (that would double-count the priors), or
  weights hard-coded in the engine (a domain couldn't tune them, and the trace couldn't
  show them).
- *Where:* `DEFAULT_WEIGHTS`; `ConfidenceSettings.weights` in `core/policy/pack.py`.

**B3. Consequence worth knowing: losing support for a claim never *raises* the score.**
Unsupporting a claim removes its sources from `source_reliability`, which can raise that
component when the lost claim sat on the weakest source. Claim support loses a factor
`(k-1)/k`, while the reliability mean gains at most `k/(k-1)`, counted with weight 0.5.
The overall therefore always falls, **as long as the source-reliability weight is no
larger than the claim-support weight**. A pack that inverts them can break this.
- *Where:* property test `test_losing_support_never_raises_confidence` (200 random cases).

**B4. Values and the overall are rounded to 6 decimals; the trace compares with a
tolerance of 1e-6.**
- *Why:* replays on other platforms (or a trace re-validated on load) can't fail on the
  last bit of a `pow`.
- *Where:* `PRECISION`, `TOLERANCE`.

## C. The components

Each component is in [0, 1], with 1 meaning "no reason for doubt from this angle", and
each names the graph nodes that drove it (`refs`, which become `weighed` edges).

**C1. `claim_support`: credited share of the agent's claims.** A claim earns 1 when
SUPPORTED deterministically, 0.5 (`LLM_SUPPORT_CREDIT`) when only the LLM layer
supported it, and 0 when contradicted or unsupported. A proposal with no claims scores 0.
Refs: the verifications that didn't earn full credit.
- *Why:* principle 3 classifies every claim, and this turns that classification into a
  number. The LLM is never the only gate (principle 1), so its support counts less than
  a deterministic match but more than nothing. Zero claims means nothing could be
  checked, which is not "no doubt".
- *Instead of:* weighting claims by how decisive their field is. A decisive field is
  already covered: if its claim fails, the rule reading it goes NOT_EVALUABLE, and the
  missing item lowers completeness. Weighting here would count it twice and make the
  component impossible to recompute without the verification pack.
- *Instead of:* full credit for LLM support (the LLM would then be an equal gate).

**C2. `source_reliability`: mean, over the SUPPORTED agent claims, of how likely the
evidence behind each is right.** A claim rests on independent *bases*
(`claim_bases()`). A basis is right if all its sources are (`prod r_s`), and a claim is
wrong only if every basis is (noisy-OR: `1 - prod(1 - r_b)`). Here `r_s` is the mean of
the source type's Beta prior; an undeclared type gets the default prior's mean (0.5). A
claim with no traceable basis counts 0. With no supported claim the component is 0.
- *Why:* it is the only component that looks at *where* the support comes from: a claim
  "supported" by a self-reported form is weaker than one supported by a system of
  record. Noisy-OR rewards real corroboration (two independent sources agreeing), and
  the product within a basis penalises derived values that need several sources to all
  be right. Unsupported claims are excluded because the proposal doesn't rest on them.
- *Instead of:* the minimum over claims (one weak claim would dominate), or the mean
  over *all* case sources (sources nobody relied on would move the score).
- *Where:* `_source_reliability()`; the reliabilities used are recorded in
  `ConfidenceBreakdown.source_reliability` for every source type of the case.

**C3. One definition of "evidence basis", shared by conflicts and confidence.**
`claim_evidence` moved to the new `core/contracts/lineage.py`, alongside a new
`claim_bases()`. The conflict detector now calls `claim_bases()` instead of its private
copy (its tests pass unchanged).
- *Why:* the conflict vote and the confidence score must not disagree about which
  sources stand behind a claim. It also lets the trace recompute reliability from its
  own contents (E1).
- *Instead of:* a second implementation in the scorer (two definitions drift).

**C4. `agreement` (optional): `(k + 1) / (n + 1)`, where `n` counts the distinct re-runs
that differ from the original and `k` those reaching the same decision.**
Only present when samples were given.
- *Why:* it is the share of *all* runs, the original included, that reached the
  proposed decision. Unanimity gives 1.0 (neutral), so providing samples never penalises
  a stable agent. No sample set can drive it to 0, so one disagreeing re-run can't zero
  an otherwise solid score. Duplicate samples, and samples byte-identical to the
  proposal, count once at most: they say nothing about stability.
- *Instead of:* `k / n` (one disagreeing sample gives 0, which wipes out the overall in
  a product), or a Laplace estimate `(k+1)/(n+2)` (it is below 1.0 even when every run
  agrees, so sampling would *lower* a stable agent's confidence).
- *Where:* `_agreement()`, `SelfConsistency.distinct()`.

**C5. `conflict`: `prod(1 - severity * doubt)` over conflicts; `doubt = 1 - top share`.**
A conflict that was not weighed into sides costs `UNWEIGHED_CONFLICT_DOUBT` (0.5) if
unresolved and nothing if resolved.
- *Why:* the shares already say how much weight the losing readings keep (ADR-026), so
  a clear resolution (0.95 vs 0.05) costs little and a coin flip costs a lot. Severity
  (1.0 for a decisive field, 0.5 otherwise; B12 of Phase 4) scales it. Several
  conflicts compound, consistent with B1.
- *Instead of:* a fixed penalty per conflict (ignores how clear the vote was), or only
  counting unresolved ones (a resolved 0.6/0.4 split is still real doubt).

**C6. `completeness`: `1 - sum(impact weight) / n`.** `n` counts the fields the policy
rules read, plus any other field listed as missing (a derived field's missing inputs).
A blocking item weighs 1, a degrading one 0.5. With no requirements the value is 1.0.
- *Why:* "what fraction of the information the policy needs was established" is
  readable and recomputable from the trace alone. Blocking gaps cost more because the
  policy said so (`on_missing`).
- *Instead of:* `prod(1 - w)` per item (no notion of how much was needed in total), or
  using the verification pack's full field list (it is not in the trace, so it couldn't
  be recomputed).

**C7. `policy_flags`: `1 - flagged / rules evaluated`, counting only FAIL results with
effect FLAG.**
- *Why:* honours ADR-008. A rule that is NOT_EVALUABLE with `on_missing: flag` is
  already counted by completeness (as a missing item), so it is excluded here to avoid
  double counting.

**C8. Not components (deliberately):** omissions, contradictions and unresolved
references. Each already blocks approval, and contradictions and unresolved references
already zero their claims' support. `agent_reliability` stays `None` until outcomes
exist.

## D. Self-consistency samples

**D1. Samples are re-runs of the agent, submitted with the proposal and counted by the
auditor; the auditor never runs the agent.**
- *Why:* the auditor is independent of the agent (principle 1) and, over REST, can't
  call it anyway. The integration re-runs the agent; the auditor only counts decisions.
- *Instead of:* the agent reporting its own agreement rate (self-grading), or the
  auditor holding a callable into the agent (breaks independence, and the REST API).

**D2. A sample must be the same agent and version on the same task (kind and case);
otherwise `SampleMismatchError` (HTTP 422).**
- *Why:* samples from another case would measure nothing about this decision.
- *Where:* `SelfConsistency.from_proposals()`; `AuditRequest` validates the same way.

**D3. The trace records each sample's ID, content hash and proposed decision
(`AuditTrace.self_consistency`); the hashes join the input fingerprint.**
- *Why:* samples are inputs, so replay must cover them: the same samples give the same
  audit, and a changed sample is a different input. With no samples the fingerprint
  payload is unchanged, so existing traces keep their fingerprints.
- *Instead of:* embedding whole sample proposals (bloats every trace for a count), or
  keeping only counts (the trace couldn't recompute agreement, and a narrated count
  would pass).

**D4. Integration surface:** `AuditPipeline.audit(proposal, samples=())`;
`POST /audit/sampled` with an `AuditRequest {proposal, samples}`, while `POST /audit`
is unchanged; `HttpAuditor` picks the endpoint; `@audited(auditor, samples=N)` calls the
agent N more times with the same arguments. The first call is the proposal that gets
audited.
- *Why:* optional means zero cost when unused. Existing clients, and auditors written
  as one-argument functions, keep working.
- *Limitation:* the SDK can't set the agent's temperature. A deterministic agent gives
  unanimous, uninformative samples (neutral, so harmless), and if their bytes are
  identical they are deduplicated.

## E. Where the logic lives and how the trace checks it

**E1. The scorer is a pure function in `core/contracts/confidence.py`, and the trace
recomputes the whole breakdown.** `AuditTrace` rebuilds every component (value, weight,
refs) and the overall from its own findings, using the weights, threshold and source
reliabilities the breakdown records. It rejects any mismatch, an unknown method, a
missing or extra component, a reliability map that doesn't cover exactly the case's
source types, and a claim of calibration.
- *Why:* principle 2: the trace is computed, not narrated. This is the same pattern as
  `compute_blockers` (ADR-007) and the missing-information ranking (ADR-027), so a
  confidence of 0.9 on a trace whose claims are all unsupported can't be stored.
- *Instead of:* checking only the formula, or trusting the stage. Either way, a
  hand-edited breakdown would pass.
- *Consequence:* every hand-built trace (the example and the test builders) now carries
  real, recomputed numbers. The example trace's confidence changed from an invented
  0.53 to the computed 0.32 (still below its 0.7 threshold). The test builders' `seal()`
  rescores after each mutation and can opt out for tamper tests.

**E2. The stage (`evidence_confidence@1.0.0`) only gathers configuration.** It reads the
threshold and weights from the policy pack (the stage's own threshold when there is no
pack) and the reliability of each of the case's source types from the source priors.
- *Why:* everything that needs the outside world is resolved in one place and recorded;
  everything else is recomputable.

**E3. The policy pack gets a `confidence:` section (`escalation_threshold`, `weights`);
both shipped packs state `escalation_threshold: 0.5` explicitly.**
- *Why:* how sure is sure enough is a domain decision, like `min_margin`. It is part of
  the pack's content hash, so a threshold change is a new pack version in every trace.
  Unknown component names and negative, infinite or NaN weights fail when the pack loads.
- *Instead of:* a threshold only on the stage constructor (invisible to the pack
  version).
- *Note:* when a pack exists, its threshold wins over the stage argument. The stage
  argument is only the no-pack fallback.

**E4. The decide stage (still the stub rule) now states confidence in its rationale**
(`stub_decider@0.2.0`).

**E5. The scorer being a contract means the SDK can import it, and that is acceptable.**
- *Why:* `compute_blockers` set the precedent: the functions a trace re-checks itself
  with are part of the shared contract, so any party (a client, an auditor of the
  auditor) can verify a trace independently. An agent that runs the scorer gains
  nothing: it can't issue a verdict, and the trace rejects a breakdown its own findings
  don't produce. The verifier, policy engine and stages stay out of the SDK's reach.
  The ARCHITECTURE.md trust-boundary note was corrected to say exactly this.
- *Instead of:* putting the scorer in the engine. The trace (a contract) couldn't
  recompute it, and the breakdown would have to be trusted.

## F. Behaviour changes

- **Verdicts can now be APPROVE (and DENY when the agent proposed it).** Before this
  phase, confidence was 0.0 and every verdict escalated. A proposal with no blockers and
  confidence at or above the threshold now gets the agent's decision. The first real
  approval through the full stack is the Phase 5 demo's clean loan file (0.869).
- Tests that pinned "everything escalates" now assert the real decision rule (escalate
  iff any blocker, including LOW_CONFIDENCE). The engine invariant test also checks
  `claim_support` against its own oracle count.
- The test-only "always confident" stage is gone. Generated cases reach APPROVE and DENY
  by running the real scorer with threshold 0.

## G. Known weaknesses

- **Uncalibrated.** The weights, the LLM credit (0.5), the impact weights (1/0.5), the
  unweighed-conflict doubt (0.5) and the threshold (0.5) are all hand-set. The
  components are a defensible decomposition, but the numbers are not evidence of
  anything until Phase 7 fits them to outcomes.
- **Independence assumptions.** The noisy-OR and the basis product treat sources as
  independent, the same assumption as the conflict weighting (an application row typed
  from the paystub is not independent of it).
- **Uncited corroboration earns nothing.** A claim's bases are what its *verification*
  rested on. If the agent cites the bureau's debt and the application states the same
  debt, the application doesn't raise that claim's reliability.
- **The observer's choice of reading matters.** A derived observation uses one reading
  per input. In the demo, the DTI rests on the application's debt reading (0.6), not the
  bureau's (0.95), even though they agree, so DTI reliability is 0.48. This is
  conservative, but arbitrary.
- **Self-consistency measures stability, not correctness.** A consistently wrong agent
  scores 1.0. The auditor also can't tell genuine re-runs from fabricated ones (beyond
  exact duplicates); samples come from the integration side.
- **Completeness depends on the rules.** With no policy pack nothing is required, so
  completeness is 1.0: the score is only as demanding as the declared policy.
- **The B3 guarantee depends on the weights.** A pack that weights source reliability
  above claim support can make losing a claim raise the score.

## H. Deferred (not built in this phase)

- Calibration of `overall` against outcomes, calibration curves, and learning the
  weights (Phase 7). `calibration: calibrated` is defined in the contract, but nothing
  produces it yet.
- `agent_reliability` (the proposing agent's track record): needs outcomes.
- Updating source priors from outcomes (feedback phase); the priors are still hand-set.
- The real decide stage, DENY vs ESCALATE precedence, and the open verdict-vocabulary
  question (APPROVE/DENY vs ALLOW/BLOCK).
