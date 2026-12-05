# Phase 4 decisions: policy engine, conflicts, missing information

Every design choice made while building Phase 4, with the reason behind it and the main
alternative that was rejected. The short, durable versions are ADR-025 to ADR-028 in
[DECISIONS.md](DECISIONS.md); this note is the complete log, including the small calls
that don't merit an ADR.

Each entry gives the **decision**, **why**, what it was chosen **instead of**, and
**where** it lives.

---

## A. Policy packs and rules

**A1. Five rule kinds, as a union discriminated on `kind`.**
`threshold`, `required_evidence`, `source_requirement`, `human_approval`, `forbidden`.
- *Why:* each kind has its own required fields and checks (a threshold needs an
  operator and operand, a forbidden rule needs something to forbid). With a union,
  nonsense rules fail when the pack loads, and the JSON Schema documents each kind.
- *Instead of:* one rule shape with optional fields (every combination would validate),
  or expression strings like `dti <= 0.43` (injection risk, not validatable, and the
  trace couldn't say which value failed).
- *Where:* `core/contracts/policy.py`.

**A2. Rule IDs are namespaced `rule_<pack>.<name>` and unique in a pack.**
- *Why:* traces from different packs can be compared, and a rule ID alone tells you
  which pack it came from.
- *Instead of:* free IDs, which two packs could both use.
- *Where:* `core/policy/pack.py`.

**A3. A pack is strict YAML, versioned by content hash (`loan@<12 hex>`), and chosen by
`task.kind`; one pack per task kind.**
- *Why:* the same rules mean the same version, so a replay detects any rule change.
  Duplicate YAML keys are an error, since they would silently overwrite. Two packs
  claiming one task kind is an error, since which one applied would be ambiguous.
- *Instead of:* hand-bumped version strings, which get forgotten.
- *Where:* `core/policy/pack.py`, `plugins/policy_packs/`.

**A4. `human_approval` can only escalate. It passes when the value is ≤ `above`.**
- *Why:* "above 50,000 a person decides" is a routing rule, not a rejection. Letting it
  deny would turn a review threshold into an automatic refusal.
- *Instead of:* modelling it as a `threshold` with `on_fail: escalate`. That works, but
  then nothing stops someone setting `deny`, and the trace loses the intent.
- *Where:* `HumanApprovalRule` in `core/contracts/policy.py`.

**A5. `forbidden` rules check three things: the proposed decision, the tool calls the
agent reports, and case-file sources of forbidden types.**
- *Why:* an agent may not report everything it did. If a hard-pull tool's output is in
  the evidence store, the rule finds it even when the agent didn't report the call. The
  trace recomputes the status and the subjects (the proposal, tool calls and sources
  found), so a result can't hide a finding.
- *Instead of:* checking only reported tool calls (trusts the agent's self-report,
  against principle 1).
- *Where:* `forbidden_findings()` in `core/contracts/trace.py`.

**A6. `required_evidence` is never NOT_EVALUABLE. It passes iff the field has a usable
claim, and fails otherwise.**
- *Why:* "the evidence is missing" is exactly the failure this rule exists to report.
  NOT_EVALUABLE would hide it behind `on_missing`.
- *Instead of:* treating "no value" like other rules do (not evaluable).
- *Where:* `core/policy/evaluate.py`; enforced in the trace.

**A7. Field rules read only *usable* claims: the auditor's observations plus SUPPORTED
agent claims.**
- *Why:* otherwise the agent could pass any rule by asserting the right value
  (ADR-008).
- *Instead of:* evaluating the proposal's claims as submitted.
- *Where:* `core/verification/usable.py`.

**A8. When usable claims conflict, a rule is evaluated in every "world", and its status
counts only if all worlds agree.** A field with no conflict has one world. A resolved
conflict gives one world, the winning side. An unresolved conflict gives one world per
side. If the worlds disagree, the rule is NOT_EVALUABLE.
- *Why:* the evaluator must not pick a side the evidence did not pick. A disputed
  income that clears the minimum on both readings still passes, and one that clears it
  on only one reading is honestly undecided.
- *Instead of:* using the most reliable reading (that would be a second, unrecorded
  conflict resolution), or failing whenever there is any conflict (over-blocks when
  the dispute doesn't matter).
- *Where:* `worlds()` in `core/policy/evaluate.py`.

**A9. Within a world, a rule reads the auditor's observations. It uses SUPPORTED agent
claims only where there is no observation.**
- *Why:* an agent claim verified against an observation adds no information. And a
  unit-less agent claim next to a unit-bearing observation would otherwise make a
  currency threshold not evaluable.
- *Instead of:* reading every usable claim in the world equally.
- *Where:* `_own_readings_first()` in `core/policy/evaluate.py`.

**A10. No unit conversion. A threshold in EUR on a USD value is NOT_EVALUABLE, and its
explanation says why.**
- *Why:* conversion needs a dated FX rate, which is evidence in its own right.
  Converting silently would insert an unaudited number into the decision.
- *Instead of:* a built-in FX table.
- *Where:* `check_threshold()` in `core/policy/evaluate.py`.

**A11. `source_requirement` counts *distinct* sources, per world.**
- *Why:* two readings from one DB row are not corroboration, and two sources that
  disagree do not corroborate each other.
- *Instead of:* counting claims.
- *Where:* `_counted_sources()` in `core/policy/evaluate.py`.

**A12. Every result carries the claims it read, the evidence those claims rest on, the
subjects it judged, and a one-line explanation. The trace recomputes the evidence
list.**
- *Why:* the brief asks for evidence refs. Recomputing them (following derivations down
  to their sources) means a result can't cite evidence it didn't use.
- *Instead of:* letting the evaluator list evidence freely.
- *Where:* `claim_evidence()` in `core/contracts/trace.py`.

**A13. Kept `on_missing` with default `escalate`.**
- *Why:* a rule that can't be evaluated must not pass silently (abstain when unsure). A
  soft rule can set `flag`.
- *Where:* `BasePolicyRule`.

**A14. Shipped packs: `expense` and `loan`. Between them they use every rule kind, and
a test checks that every rule reads a field its verification pack declares.**
- *Why:* proves the five kinds cover two unrelated domains, and catches typos in field
  names when the packs load, not at audit time.
- *Where:* `plugins/policy_packs/`, `tests/policy/test_pack.py`.

## B. Conflicts and their resolution

**B1. Only usable claims take part in conflicts.**
- *Why:* an unverified agent assertion is not evidence. Letting it create a conflict
  would let an agent block or swing a vote by asserting values.
- *Instead of:* comparing every claim in the proposal.
- *Where:* `core/conflicts/detect.py`.

**B2. Readings are split into sides by the verification pack's comparison rules (type,
unit, tolerance), grouping greedily against each side's first member.**
- *Why:* reuses one definition of "agrees" across verification and conflicts, and is
  deterministic.
- *Instead of:* clustering (order-sensitive in other ways, and harder to explain).
- *Known limit:* with a tolerance, chains (a ≈ b ≈ c, but a ≉ c) depend on order. The
  order is by claim ID, so the result is stable.
- *Where:* `split_into_sides()`.

**B3. Free-text fields are never split. A unit mismatch counts as a conflict.**
- *Why:* code can't tell whether two texts disagree, and guessing would raise false
  conflicts. 430 EUR and 430 USD are different amounts.
- *Where:* `core/conflicts/detect.py`.

**B4. Weighting: a side's weight is the sum of log-odds over its distinct evidence
bases, and shares are the softmax of the weights.** A basis is the set of sources that
must all be right for a reading to be right. Its reliability is the product of their
prior means.
- *Why:* under explicit assumptions (independent bases, exactly one true side, a
  uniform prior over sides) the share is the naive-Bayes posterior. That is a defined
  computation, not a heuristic score. Two agreeing independent sources outweigh one
  stronger source, which is the behaviour we want.
- *Instead of:* majority by count (five copies of one bad row would win), or "highest
  reliability wins" (no notion of margin).
- *Where:* `basis_weight()`, `softmax()`.

**B5. A basis counts once per side, however many readings rest on it.**
- *Why:* one paystub read twice is still one paystub.
- *Where:* `_bases()`.

**B6. A derived reading rests on all its inputs' sources at once (reliability = the
product).**
- *Why:* a DTI is right only if both the debt and the income are right.
- *Where:* `_bases()`.

**B7. A source type with no declared prior has reliability 0.5, i.e. weight 0, so it
can never tip a vote.**
- *Why:* an undeclared source must not be treated as evidence for either side.
- *Instead of:* a default prior that counts.
- *Where:* `SourceRegistry` default `Beta(1,1)`.

**B8. `min_margin` lives in the policy pack (`conflicts.min_margin`), default 0.5.**
- *Why:* how sure the auditor must be before picking a side is a policy choice per
  domain, and it changes the pack version.
- *Instead of:* a global constant in code.
- *Where:* `ConflictSettings` in `core/policy/pack.py`.

**B9. Resolved iff the margin is > 0 and ≥ `min_margin`. A tie never resolves, even
with `min_margin: 0`.**
- *Why:* a tie broken by claim ID would be an arbitrary choice presented as a decision.
- *Where:* `resolves()` in `core/contracts/findings.py`; the contract re-checks it.

**B10. The resolution's chosen claim is the top side's first observation.**
- *Why:* the auditor resolves in favour of evidence it read itself, not an agent claim.
- *Where:* `detect_conflicts()`.

**B11. The `Conflict` contract stores the sides (claims, value, unit, sources, weight,
share) and checks them: sides partition the claims, shares equal the softmax of the
weights, sides are sorted, and the resolution matches the margin.**
- *Why:* a trace can't claim a resolution its own numbers don't support (principle 1:
  the trace is computed, not narrated).
- *Where:* `Conflict._check_sides` in `core/contracts/findings.py`.

**B12. Severity: 1.0 for a decisive field, 0.5 for any other.** A decisive field is one
a rule reads (including derivation inputs), or one that is material.
- *Why:* gives later phases (confidence) a coarse signal without inventing a fine
  scale.
- *Where:* `decisive_fields()` in `core/engine/stages/conflicts.py`.

**B13. When a derivation input has disagreeing readings, the observer derives the output
once per combination of distinct readings.**
- *Why:* before this, a conflict on monthly debt left the DTI with *no* value, so the
  DTI rule was unevaluable even when the debt conflict was clearly resolved. Now the
  conflict reaches the DTI and the same vote weighs it. A combination never mixes two
  readings of one field (a ratio from one income reading times another income
  reading). More than 16 combinations is skipped with a note.
- *Instead of:* re-deriving after conflict resolution. That needs a stage writing
  observations after the conflict stage, which breaks single ownership of artifact
  slots (ADR-013).
- *Side effect:* a derived claim is now compared with the derived value built from the
  readings that supported *its own* inputs. If none match, all candidates are checked
  and any contradiction wins. The Phase 3 eval report is unchanged.
- *Where:* `derive_observations()` in `core/verification/observe.py`, `_derived()` in
  `core/verification/verifier.py`.

**B14. New blocker `CLAIM_OUTWEIGHED`: an agent claim on the losing side of a resolved
conflict blocks approval.**
- *Why:* the claim was *verified* (its own citation supports it), but the proposal
  rests on a value the weight of evidence rejected. Example: the applicant's declared
  debt against the bureau's figure.
- *Instead of:* silently replacing the agent's value (the proposal's reasoning would
  still be built on the rejected value), or reusing CLAIM_CONTRADICTED (that means
  "its own citation says otherwise", which is a different failure).
- *Where:* `BlockerCode.CLAIM_OUTWEIGHED`, `finding_blockers()`.

**B15. Descriptions report *shares* and say "hand-set priors, not calibrated".**
- *Why:* principle 7. These numbers are not probabilities until outcomes calibrate the
  priors.
- *Where:* `detect_conflicts()`.

## C. Missing information and its ranking

**C1. The required-evidence schema is the policy pack's field rules.** A field is
missing when a `required_evidence` rule fails, a `source_requirement` rule fails
(*uncorroborated*), or any field rule is NOT_EVALUABLE for lack of a usable value.
- *Why:* "required" should mean required by a rule that affects the verdict. A
  separate schema file would drift from the rules.
- *Instead of:* a separate required-fields list per domain.
- *Where:* `core/policy/missing.py`.

**C2. Each item is traced to its root: a missing derived field becomes its missing
inputs.**
- *Why:* nobody can supply "the DTI"; they can supply a paystub with the income.
- *Where:* `missing_roots()`.

**C3. Reasons: *absent*, *unverified*, *disputed* (unresolved conflict),
*uncorroborated*. One item per field; if rules disagree on the reason, this order
wins.**
- *Why:* the strongest statement about a field comes first. "Nobody states it" is more
  fundamental than "it lacks a second source".
- *Where:* `REASON_PRIORITY`.

**C4. A rule that is NOT_EVALUABLE for a reason other than a missing value (e.g. a
unit) does not create missing information.**
- *Why:* asking for "more documents" wouldn't fix it; the result's explanation names
  the real problem.
- *Where:* `missing_roots()` (a field with usable, undisputed claims has no root).

**C5. Impact is BLOCKING if any rule needing the item would deny or escalate, and
DEGRADING otherwise.**
- *Where:* `missing_information()`.

**C6. Ranking computation (defined explicitly).** Let `B` be the blockers the findings
raise now, excluding LOW_CONFIDENCE (confidence is scored after this stage). For each
item `i`:
- `clearable(i)` = the results of the rules needing `i`, plus the unresolved conflicts
  on its field, plus `i` itself;
- `would_clear(i) = B ∩ clearable(i)`;
- `unblocks(i)` = `B` is not empty and `B ⊆ would_clear(i)`.

Items are sorted by:
1. `unblocks` first;
2. then the most blockers cleared;
3. then the strongest effect among the rules needing it (deny > escalate > flag);
4. then the field name.

- *Why:* "what single item would most change the verdict" means how many reasons not
  to approve would go away. Unblocking items come first. The effect tie-break ranks the
  biggest downside first, in case the item turns out unfavourable. The field name makes
  the order total and stable.
- *Instead of:* expected value of information (needs calibrated outcome probabilities
  we don't have, principle 7), or re-running the audit per hypothetical value
  (unbounded value space, arbitrary choices).
- *Known limit:* `would_clear` is optimistic. It assumes the supplied value satisfies
  every rule.
- *Where:* `core/policy/missing.py`, `clearable_by()` and `missing_info_order_key()` in
  `core/contracts/trace.py`.

**C7. The trace recomputes `would_clear`, `unblocks`, ranks 1..n and the order from the
verdict's blockers.**
- *Why:* the ranking is a byproduct of the findings and can't be edited into a story.
- *Where:* `_missing_errors` in `core/contracts/trace.py`.

**C8. Each item suggests the source types whose field map reads the field.**
- *Why:* turns "income is absent" into "it could come from: paystub".
- *Where:* `VerificationPack.source_types_for()`.

**C9. A blocking item *and* the rule that can't be evaluated without it both block.**
- *Why:* they are two distinct findings (a rule result and a missing item), and
  supplying the item clears both, which is exactly what `would_clear` counts.
  Consistent with the example trace.

**C10. Forbidden rules never ask for information.**
- *Why:* they judge what the agent did, not what the file lacks.

## D. Pipeline and plumbing

**D1. Three real stages replace the stubs: `reliability_conflicts@1.0.0`,
`policy_engine@1.0.0` and `missing_info_ranker@1.0.0`. The logic lives in
`core/conflicts/` and `core/policy/`, and does not import the engine.**
- *Why:* testable without a pipeline, and the stage is a thin adapter.

**D2. The pipeline takes a policy registry *or* fixed rules, not both; both is a
configuration error.**
- *Why:* two sources of rules would make "which rules applied" ambiguous.

**D3. `ComponentVersions.source_priors` is always filled, even with no priors (the
empty registry has a version).**
- *Why:* the priors change conflict resolutions, so a replay must detect a prior
  change.

**D4. The loan verification pack gains `/monthly_debt` on the application row, and
there is a new loan priors file:** paystub `Beta(8,2)`, application DB `Beta(6,4)`,
credit bureau `Beta(19,1)`.
- *Why:* the demo's debt conflict needs both sources mapped. The priors are hand-set
  and labelled as such in the file.
- *Where:* `plugins/verification_packs/loan.yaml`, `plugins/source_priors/loan.yaml`.

**D5. The graph uses conflict sides to decide which claims contradict each other
(builder 0.3.0).**
- *Why:* readings on the same side agree even if not byte-equal (tolerance). Only the
  other side's evidence contradicts a claim.
- *Where:* `core/graph/build.py`.

**D6. Not done in this phase (deliberately):**
- The decide stage is still the stub (any blocker escalates), so a policy DENY
  escalates for now.
- Confidence is still 0.0.
- The verdict-vocabulary question (APPROVE/DENY vs ALLOW/BLOCK) is open for the decide
  phase.

## E. Known weaknesses

- **Hand-set priors:** the priors are assumptions, so every share is uncalibrated until
  the feedback phase updates them from outcomes.
- **Independence:** the weighting treats sources as independent. An application row
  typed from the paystub is not, and would be double-counted.
- **Derived conflicts can disagree with input conflicts:** a derived conflict weighs
  products of reliabilities. A shared input lowers both sides, so a DTI conflict can
  stay unresolved while the debt conflict behind it resolves.
- **No cross-field consistency:** monthly income × 12 vs annual income is not checked.
  Conflicts are per field.
- **Optimistic ranking:** the ranking says what *could* clear blockers, not what is
  likely to.
