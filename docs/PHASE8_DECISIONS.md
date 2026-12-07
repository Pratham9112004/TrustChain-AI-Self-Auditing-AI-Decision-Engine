# Phase 8 decisions: error attribution

Every design choice made while building Phase 8, with the reason behind it and the main
alternative that was rejected. The short, durable versions are ADR-041 to ADR-044 in
[DECISIONS.md](DECISIONS.md). Four choices were settled in a planning round before the
build (marked **[planned]**); the rest were made during it. The evidence for the
acceptance criterion is the generated [planted-cause report](reports/phase8_attribution.md).

Each entry gives the **decision**, **why**, what it was chosen **instead of**, and
**where** it lives. Section I lists the limits plainly; section J what was found wrong
along the way.

---

## A. What an attribution says

**A1. The brief's seven causes, plus a detail code [planned].** `ErrorCategory` is
exactly BAD_EVIDENCE, MISSING_EVIDENCE, UNRESOLVED_CONFLICT, POLICY_GAP,
AGENT_REASONING_ERROR, MISCALIBRATION, IRREDUCIBLE_NOISE. `CauseDetail` says which
variant (e.g. `threshold_too_loose` vs `material_field_unguarded` for a policy gap;
`decision_against_policy` vs `misreported_evidence` vs `reference_disagrees` for the
agent). Each category fixes the party blamed (source, auditor, policy, agent, chance) and
the kind of graph node it may point at (`check_blame`).
- *Why:* the judging brief names these seven; a detail keeps actionable precision without
  multiplying top-level classes.
- *Instead of:* the Phase 0 taxonomy (`source_unreliable`, `verification_error`, ...),
  which did not match the brief one to one. It was replaced, not extended.
- *Where:* `core/contracts/attribution.py`.

**A2. Two concerns: the verdict and the proposal.** The *verdict* concern explains the
auditor's regret; the *proposal* concern explains why the agent proposed a wrong
decision, even when the auditor caught it (no regret). `primary` is the top verdict cause
when the verdict cost regret, else the top proposal cause.
- *Why:* "the auditor let a wrong approval through" and "the agent proposed a wrong
  approval" are different questions with different owners.
- *Instead of:* one cause list, which mixes "fix your agent" with "fix your policy".

**A3. Regret, not right/wrong.** An executed wrong decision costs 1, a needless block 0.5,
a needless escalation 0.1 (per domain, `plugins/attribution/*.yaml`; expense: 0.3 and
0.05). Escalating or blocking a wrong proposal costs nothing.
- *Why:* a verdict can be wrong in degrees; a needless escalation is a person's time, not
  a bad loan.
- *Instead of:* binary wrong/right, which would make "escalate everything" perfect.

**A4. The record recomputes itself.** `ErrorAttribution` stores its coalition table; the
validator re-derives the regret from the correctness fields, every coalition's value
from its verdict and costs, the causes from the Shapley values, and `primary` from the
causes. A record that claims what its own table does not give is refused.
- *Why:* the same rule as traces and the learning ledger: the record is a byproduct of
  computation, not a story.
- *Where:* `ErrorAttribution._consistent`, `causes_from_game`.

## B. Counterfactual replays

**B1. Interventions on the audit's inputs, replayed through the real pipeline.** A
`CounterfactualRunner` re-runs a stored trace from the earliest stage a change touches:
evidence or proposal from OBSERVE, rules from DETECT_CONFLICTS (or EVALUATE_POLICY when
the changed rules read the same fields), a threshold from ASSESS_CONFIDENCE. Earlier
slots come from the trace.
- *Why:* the counterfactual must be computed by the same code that made the verdict;
  partial replay keeps 64 replays per audit affordable.
- *Instead of:* re-implementing "what would the verdict have been" as separate logic,
  which could disagree with the pipeline.
- *Where:* `core/attribution/counterfactual.py`.

**B2. Faithfulness check first.** Before attributing, the engine replays the audit
unchanged from OBSERVE; if that does not give the stored verdict, the audit is skipped
with a reason (its pipeline is not the one that made it).
- *Why:* a counterfactual on the wrong pipeline explains nothing.

**B3. Evidence is corrected through the verification pack's field map.** A JSON-pointer
excerpt gets the revealed value (in the original JSON type); a text excerpt has the
regex `value` group rewritten (keeping its number format); the evidence ID is kept. A
missing field is supplied as a new excerpt of an existing source at the pointer the map
reads it from, never as a new document layout.
- *Why:* the auditor's own reading rules decide what an excerpt says, so the corrected
  excerpt is read exactly as a real one would be.
- *Instead of:* overriding observations directly, which skips verification and conflict
  detection, the very stages being tested.

## C. The game

**C1. Exact Shapley values over at most six players; the residual is noise.** Value =
realized regret of the replay with the coalition's interventions applied. Each player's
share is its Shapley value of regret removed; what all players together cannot remove
is IRREDUCIBLE_NOISE. Negative values are clipped (an intervention that makes things
worse is not blame) and shares renormalized.
- *Why:* order-independent, splits joint causes fairly, and with ≤ 6 players exact
  (64 replays) is cheap.
- *Instead of:* a rule cascade (order decides the answer) or sampled Shapley (noise
  where none is needed).

**C2. Players are pruned to those that matter.** A candidate joins only if it changes
the value alone or removes something with all other candidates applied.
- *Why:* keeps games small; a player that never changes anything has Shapley value 0.

**C3. Which interventions are players.**
- `evidence:<source>`: a decisive field (read by a rule, feeding one through a
  derivation, or material) where the source disagrees with the revealed fact →
  BAD_EVIDENCE; UNRESOLVED_CONFLICT instead when another source had the truth and a
  conflict on that field exists (the auditor had the truth and did not use it).
- `missing:<field>`: a decisive fact the outcome revealed that no source stated →
  MISSING_EVIDENCE.
- `policy`: the best admissible policy variant for this audit (section D) → POLICY_GAP.
- `threshold`: gating on the calibrated probability (section E) → MISCALIBRATION.
- `agent`: the reference agent's proposal (truth mode) → AGENT_REASONING_ERROR.

**C4. Escalations the policy mandates are not errors.** If every blocker of a right
proposal's verdict comes from a forbidden-action or human-approval rule (e.g. "an agent
may not deny on its own"), the audit is not attributed (counted as `mandated`), and a
replay ending that way costs 0 (`Coalition.mandated`).
- *Why:* hard constraints are never second-guessed (principle 4); counting them as
  needless escalations would blame noise for the policy working.
- *Where:* `mandated`, `mandated_by` in `core/attribution/engine.py`.

## D. Policy variants

**D1. One-rule variants generated from the packs.** Each threshold rule moved by 2.5%,
5% and 10% (tighter and looser; integers round outward), human-approval limits likewise,
a new escalating rule for each material field no rule reads, `on_missing: flag` →
escalate, soft flagging rules → hard escalate.
- *Why:* a bounded, explainable search space; each variant is a sentence a policy owner
  can read.
- *Instead of:* learning a new policy (unbounded, not explainable, overfits).
- *Where:* `core/attribution/variants.py`.

**D2. A variant is a player only if admissible on the history without the case.**
Truth mode: expected regret saved ≥ 1.0 over all other judged audits. Production:
realized regret, at least 5 changed verdicts, gain > 0, one-sided z ≥ 1.645.
- *Why:* otherwise a variant that happens to block this one case is hindsight, not a
  policy gap.
- *Instead of:* any variant that flips the case (that would attribute every error to a
  policy that stops it).

**D3. Fast path for the backtest.** A replaced rule that reads the same fields and gives
the stored rule's status and effect cannot change the verdict, so only that rule is
evaluated; otherwise the audit is replayed from policy. A test checks the fast path
equals a full replay for every variant on every judged audit of a small deployment.
- *Why:* the backtest is (variants × history) replays; this made it ~5× faster.

## E. Miscalibration

**E1. The threshold player gates on the calibrated probability.** It replaces the raw
threshold with the raw score at which the calibration model in force reaches the pack's
threshold (bisection; the map is monotone).
- *Why:* "the auditor's confidence was miscalibrated" is only testable as "had it used
  its calibrated confidence, would it have decided otherwise?"

**E2. The model in force when the audit was decided, by audit-log order.** Not the model
named in the feedback record (fitted at outcome time, possibly on later audits).
- *Why:* blame must use only what the auditor could have known; the log order holds even
  when a simulator compresses time.
- *Where:* `LearningLoop.calibration_in_force`.

**E3. A decreasing calibration map.** A Platt fit can come out with a negative slope.
Below (or above) the threshold everywhere, the equivalent raw threshold is 1.0 (0.0); if
it crosses the threshold, no raw threshold is the same gate and there is no player.
- *Why:* such a map says the score's ranking is broken, which a threshold cannot repair.

## F. The agent [planned]

**F1. An optional replay hook.** With an `AgentReplayer` (`rerun(trace, evidence)`),
the proposal concern is its own Shapley game: the agent re-run on corrected evidence,
plus the reference agent as a player. Without one (a REST agent), causes are read from
the trace: (1) a proposal that breaks a hard rule *on the evidence it was given* →
`decision_against_policy`; (2) a claim its own evidence contradicts →
`misreported_evidence`; (3) otherwise the cited wrong sources or missing fields, equal
shares; (4) otherwise noise.
- *Why:* most agents cannot be re-run by the auditor; the trace still shows what the agent
  did with what it had.
- *Instead of:* requiring a hook (excludes non-Python agents) or an LLM guess.
- *Note:* an earlier version of rule (1) checked the *corrected* facts, which blamed an
  agent that faithfully followed an inflated paystub. Fixed: following wrong evidence is
  the evidence's fault.

## G. Truth and production [planned]

**G1. Two reference modes on the same stored audits.** `simulator_truth`: every true
fact, the true probability that a decision is right (expected-regret backtests), the
agent hook and a bug-free reference agent. `production`: only the facts the outcome
revealed, realized-regret backtests with a significance test, no agent hook.
- *Why:* simulator worlds give ground truth to test against; a deployment has only its
  outcomes. Running both on the same audits shows what the approximation loses.
- *Where:* `core/attribution/reference.py`; `SimReference` and `PartialReference` in
  `demos/phase8_attribution.py` (ground truth never enters core or plugins).

**G2. The acceptance bar applies to truth mode; production is reported, not barred.**
Pre-registered: top-cause accuracy ≥ 0.9 and every cause's recall ≥ 0.8.

## H. Scope, storage, surfaces

**H1. Every judged audit with regret > 0, ranked; plus agent causes for wrong proposals
the auditor caught [planned].** Right audits and mandated escalations are counted, not
attributed.

**H2. Append-only storage in the hash-chained log.** The ID covers trace, mode, method
version, settings version and the judged-history size: a later attribution on more
outcomes is a new record; a repeat (only `created_at` differs) is a no-op; anything else
under the same ID is refused.
- *Instead of:* overwriting with the latest, which loses what was concluded when.
- *Where:* `core/attribution/store.py`, `attributions` table.

**H3. Reports and recommendations.** Regret by cause, by source type (and cause), agent
totals (wrong, caught, by cause), and deterministic recommendation templates for causes
with ≥ 3 audits and ≥ 5% of the regret (agent findings regardless of share). Nothing is
applied automatically.

**H4. Surfaces.** API: `POST /attribution/run`, `GET /attribution/report`,
`GET /attribution/{trace_id}` (production mode, `create_app(..., attribution=...)`). CLI:
`python -m cli attribute --db F --all [--save] [--report]` and `--verify`.

## I. Limits (read before trusting the numbers)

- **The planted run shows the machinery works, not that it is accurate on real errors.**
  Every probe has exactly one defect, chosen from the seven the engine was built to find.
  Truth mode scores 1.00; that is the design working, not an accuracy estimate.
- **Production matches truth here only because the simulated outcome reveals every fact
  the defects touch.** `production_partial` (the outcome hides the prior-default flag)
  turns all 20 missing-evidence probes into noise. Real lenders also face selective
  labels (no outcome for denied applicants); the simulator does not impose them.
- **Probes are audited before any of their outcomes are revealed.** Played one by one, a
  stream of cases that are all errors teaches the loop that errors are the norm (in the
  first full run, the later noise probes came out as miscalibration and later conflict
  probes as noise). A real deployment's errors are a minority of its stream.
- **The hidden-risk world needed a strong effect.** At +3.5 log-odds of hidden risk,
  approvals were still right ~60% of the time: the calibrated probability stayed above
  the 0.5 gate and the errors were, correctly, noise. The run uses +5.0.
- **Joint defects split weight.** With several defects the top cause is less meaningful;
  the shares are the answer.
- **Six players at most.** More interventions that matter → the audit is skipped with a
  reason.
- **A policy gap is only found among one-rule variants** (D1).
- **Cost.** The full run (400 warm-up audits, 140 probes, 3 modes, aggregate over the 360
  audits) takes about 6 minutes; one attribution replays up to 64 counterfactuals.

## J. Found wrong during the build (fixed, with tests)

1. **Memoized policy candidates.** All candidate variants share the player ID `policy`;
   the replay cache keyed on player IDs returned the first variant's value for every
   other variant, so most policy gaps were missed. The cache now keys on the variant.
2. **Decreasing calibration fits** inverted to "escalate everything" (E3).
3. **Mandated escalations inside coalitions** cost 0.1 and showed up as noise (C4).
4. **Agent rule (1)** blamed agents that followed wrong evidence (F1).
5. **The calibration model at outcome time** instead of decision time (E2).
6. **`attribute()`** leaked an internal exception for mandated escalations.

## K. Deferred

- Selective labels and outcome delay in the simulator.
- Multi-rule policy variants and variant search beyond the generated families.
- Re-deriving an attribution against the history it was made on (`--verify` compares
  only attributions made on the current history).
- Using attributions to adjust anything automatically (priors, thresholds, policies):
  recommendations stay advisory.
- A UI for games and recommendations (frontend phase).
