# Phase 10 decisions: removal and the test-kit port

Phase 10 turns the project from a REST service with business-domain demos into the core
of a plug-in auditor for AI agents (ADR-047). It adds no features: it removes what the
new product does not need, and moves every generic test onto a synthetic test kit so
nothing the tests proved is lost. The short, durable versions are ADR-047 to ADR-050 in
[DECISIONS.md](DECISIONS.md).

Each entry gives the **decision**, **why**, what it was chosen **instead of**, and
**where** it lives. Section F lists what the port changed in the tests' expectations, and
section G the weaknesses.

---

## A. What was removed

**A1. The REST service, the Python SDK and their dependencies.** `api/` (FastAPI),
`sdk/` (the `@audited` decorator and its transports) and their tests; fastapi, uvicorn,
httpx2 and opentelemetry-api leave the dependencies.
- *Why:* the integration surface becomes one MCP server (Phase 11) and Claude Code hooks
  (Phase 12). A second surface would need its own security and tests for no user.
- *Instead of:* keeping REST for non-MCP agents. Every agent this targets speaks MCP.
- *Where:* `pyproject.toml`, `uv.lock`.

**A2. Every business domain.** The 20 domain YAML files (policy packs, verification
packs, source priors, attribution settings), three case-file adapters, four outcome
adapters, the simulators, all demos (Phases 1 to 9), the domain eval cases and the
tests that tested only those.
- *Why:* they existed to prove the core is domain-agnostic. The product now audits agent
  decisions; keeping five fake businesses means maintaining them forever.
- *Instead of:* keeping one domain as the canonical demo. It would teach readers the
  wrong product.

**A3. All old docs.** The README, ARCHITECTURE, DECISIONS, the Phase 4 to 9 decision
logs, the generated reports and their data. `docs/schemas` is regenerated;
`docs/examples` is rebuilt; ARCHITECTURE and README are new.
- *Why:* they described the old product, phase by phase. Agreed with the user (D12).
- *Instead of:* editing them in place: most of their text was about removed parts.

**A4. The slow report-regeneration tests and the CI step that ran them.** The Phase 7
longitudinal report, the Phase 8 planted-cause report and the Phase 9 domains report
went with `docs/reports`; their acceptance checks moved to short, seeded tests (C3).
The `slow` pytest marker is gone.
- *Where:* `Makefile`, `.github/workflows/ci.yml`, `pyproject.toml`.

## B. The test kit

**B1. A synthetic kit under `tests/`, never shipped.** `tests/kit/` holds two decision
kinds with complete plugin directories (`tests/kit/plugins/{policy_packs,
verification_packs,source_priors,attribution}`), seeded worlds, a mock agent, fixed
scenarios, the learning and attribution drivers, and the eval cases.
- *Why:* the tests must keep exercising packs, priors, worlds and agents, and none of
  that should ship.
- *Instead of:* a shipped example pack: the decision pack of Phase 11 is the real one,
  and an example would be a second thing to keep in step.
- *Where:* `tests/kit/`; the architecture test forbids shipped code from importing it.

**B2. Two kinds that mirror the removed fixtures structurally.**
`adopt_component` (a vendor quote, a component-request row, a design-review API, an FX
tool) has the shape of the old receipt-based fixture; `select_service` (a requirements
document, a decision register, a vendor-registry API) has the shape of the old
three-source lending fixture. Same field types, same derivations (product and
quotient), same material fields, same rule kinds, same priors, the same random draws in
the same order with the same seeds, the same planted defects.
- *Why:* many tests pin numbers (shares, confidence values, recovery rates) that were
  tuned on the old fixtures. An isomorphic kit keeps those numbers meaningful; a new
  world would have meant re-deriving every expectation, and a regression could hide in
  the re-derivation.
- *Instead of:* a kit made of decision-audit fixtures (a fake repository, requirements,
  a benchmark output) as the plan sketched. Decision proposals do not exist yet (Phase
  11); fixtures for them belong with that phase.

**B3. Kit records are generated in code, not stored as a fake project.** Each scenario
builds its records with the four format adapters (`tests/kit/service.py`,
`tests/kit/component.py`).
- *Why:* the tests vary records programmatically (a planted fee, a missing source);
  files would be copied and patched in every test.
- *Instead of:* `requirements.md`, `pyproject.toml` and a benchmark output on disk.

**B4. Outcomes go through the shipped generic adapter.** The kit's worlds report
`{"correct_decision": ..., "revealed_facts": ...}` to `revealed_decision`, which judges
exactly as the removed domain adapter did (approve is right if the outcome was good).
- *Why:* it is the one adapter that ships, so the learning and attribution tests now
  exercise it.
- *Instead of:* a kit outcome adapter.

## C. The port

**C1. Tests keep their intent; only fixtures change.** 43 existing test modules were
re-pointed at the kit with ordered, checked renames (field paths, source types, record
texts, IDs), then fixed by hand where a rename was not enough.

**C2. The examples are translated, not regenerated.** `docs/examples/*.json` were
renamed with one ordered map, then their content hashes, proposal hash and input
fingerprint were recomputed and the trace re-validated. The tests that read the
examples got the same map, so they stay in step.
- *Why:* the examples are hand-built to show every finding kind on one page; a
  generated audit would show what one scenario happens to produce.

**C3. Statistical acceptance checks run on shortened, seeded worlds.** The learning
check runs 300 decisions with the registry degrading at 150
(`tests/feedback/test_longitudinal.py`); the attribution check runs the planted-cause
world with a short warm-up and two probes per cause (`tests/attribution/
test_planted_run.py`). Both assert the same pre-registered criteria as the reports
they replace.
- *Instead of:* keeping the 20-minute runs as slow tests: nothing would run them.

**C4. The CLI tests use the kit's plugin directory.** They build their database from the kit's
scenarios and pass `--plugins tests/kit/plugins`. Two new tests: replaying without the
right plugin directory reports VERSION_MISMATCH, and a missing directory is a usage
error (exit 2).

**C5. Demo-only tests are not ported.** Tests that checked a demo script's output
(phase 1 to 9) went with the demos; what they checked about the core is covered by the
scenario tests in `tests/scenarios/` (planted claims, policy files, confidence variants,
the four verdicts with storage, log, replay and tamper detection).

## D. Configuration instead of hard-coded domains

**D1. The CLI takes `--plugins DIR`** for `replay` and `attribute`, defaulting to the
shipped `plugins/`; `pipeline_for` and `priors_for` take the directory too.
- *Why:* a deployment's packs live in its own directory (Phase 11: per project).
- *Instead of:* an environment variable: invisible in a command line someone copies.
- *Where:* `cli/catalog.py`, `cli/main.py`.

**D2. `default_outcome_adapters()` registers only `revealed_decision`.**
- *Where:* `plugins/outcomes/__init__.py`.

**D3. The eval harness takes `--cases`, `--packs` and `--report`.** The 16 cases were
translated into the kit's two kinds and moved to `tests/kit/eval_cases/`. A comparison
run before the old cases were deleted gave the same confusion matrix in both modes and
the same status, reason, layer and method for every one of the 65 claims (claim IDs
renamed). The test pins the headline numbers (`mock` 55/65, `baseline` 58/65, 4 of 4
omissions).
- *Why:* the verifier stays measured until the Phase 11 decision eval set exists.
- *Instead of:* dropping the eval until Phase 11.
- *Where:* `evals/claim_verification/`, `tests/evals/test_claim_verification_eval.py`.

**D4. ADR numbers are kept.** The new DECISIONS.md rewrites every ADR as it stands,
retires ADR-014 (SDK) and ADR-045 (domain demos), and adds ADR-047 to ADR-050.
- *Why:* the code cites ADRs about 190 times; renumbering would break those links.
- *Instead of:* a DECISIONS.md starting from ADR-001 again.

**D5. Core docstrings and field descriptions use neutral examples** (a quoted total, a
cost share, a vendor registry), so the regenerated JSON Schemas carry no domain words.

## E. Verification

- Full suite with line+branch coverage, warnings as errors, on Python 3.11 and 3.13;
  ruff check and format; the counts are in the phase report.
- A case-insensitive `git grep` for the five removed domains' names (the phase plan's
  exit check) finds nothing.
- The architecture test checks the new dependency rules, the layout, and that the
  removed packages stay removed.

## F. What the port changed in the expectations

- **Missing-information ranks 2 and 3 swap in the thin-file scenario.** The ranking
  breaks ties by field name, and the renamed fields sort the other way
  (`registry.trust_score` before `service.monthly_cost`). Same items, same reasons.
- **The example trace's confidence explanation lists sources in a new order**, because
  the renamed source types sort differently. Same values.
- **Claim lists in the graph tests come in a new order**, for the same reason.
- **The clean scenario's confidence is 0.901, not 0.869.** Its two sources agree on the
  monthly cost, and the auditor derives the cost share once, from one reading, chosen
  deterministically by ID. The renamed IDs choose the registry (prior 0.95) where the
  old fixture's chose the register (0.6), so source reliability is 0.812 instead of
  0.756. The test now states which reading the share rests on.
- **The CLI tamper test became two tests.** It edited the first `0.43` in a stored
  trace, which in the old fixture fell where the trace's own hashes caught it; in the
  kit trace it is a rule operand in the policy snapshot. Now one test edits the embedded
  proposal (the trace is invalid) and one edits the rule snapshot (the log fails to
  verify and the replay diverges at `evaluate_policy`). The second exposes a pre-existing
  gap, listed in G.
- **Outcome delay is 90 days instead of 365.** No feedback logic depends on time, so
  nothing else moved.

## G. Weaknesses

- **The kit mirrors the old fixtures, so it inherits their blind spots.** It tests the
  core as thoroughly as before, but not on decision audits; that starts in Phase 11.
- **The shortened statistical runs are weaker evidence than the long reports were.**
  They assert the same criteria on fewer cases; a regression that shows only late in a
  long run could pass.
- **The eval set is still small and same-author,** now also translated. The translation
  was checked claim by claim, but it is not new evidence about the verifier.
- **Non-banned domain words remain in abstract unit tests** (a receipt in policy and
  conflict tests). They are inputs to generic logic, not a domain; renaming them would
  churn tests for no gain.
- **The trace's rule snapshot is not bound by a trace-internal hash** (pre-existing). An
  edit to a snapshotted rule is caught by the audit log and by replay, but the trace
  itself still loads. Binding the snapshot to the policy pack version is a small change
  for a later phase.
- **No packs ship.** Until Phase 11 the shipped `plugins/` directory has no policy or
  verification packs, so a user auditing without their own packs gets claim-guided
  checks only.
