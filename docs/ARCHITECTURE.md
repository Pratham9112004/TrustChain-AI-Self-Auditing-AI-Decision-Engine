# TrustChain AI: Architecture

> Status: **Phase 6: verdict and audit trail.** The contracts, the staged auditor pipeline,
> the `@audited` SDK decorator and `POST /audit` run end to end (Phase 1). Phase 2 added
> evidence adapters with re-readable provenance, a SQLite evidence store that keeps raw
> content, Beta reliability priors per source type, and the evidence graph. Phase 3 makes
> claim verification real: the auditor reads its own observations through domain
> verification packs, checks every claim in three layers (deterministic matching, an LLM
> for free text with validated quotes, omitted material facts) and records the method
> used. Phase 4 adds policy packs with five generic rule kinds (PASS / FAIL /
> NOT_EVALUABLE with evidence), conflicts weighed by source reliability (resolved only on
> a clear margin), and missing information ranked by the blockers each item would clear
> ([decision log](PHASE4_DECISIONS.md)). Phase 5 scores confidence: a decomposed,
> **uncalibrated** weighted product of claim support, source reliability, optional
> agreement across re-runs of the agent, conflict, completeness and soft-rule flags,
> recomputed by the trace ([decision log](PHASE5_DECISIONS.md)). Phase 6 replaces the
> decide stub with the gate verdict (`ALLOW`, `ALLOW_WITH_WARNINGS`, `ESCALATE_TO_HUMAN`,
> `BLOCK`), assembles the trace only from per-stage stored artifacts, adds a cited
> plain-language summary, an append-only hash-chained audit log with a verifier, and
> replay from a trace ([decision log](PHASE6_DECISIONS.md)). Phase 7 learns from delayed
> outcomes, Phase 8 attributes errors by counterfactual replay, and Phase 9 runs three
> more agents in three domains (refund approval, code-change review, support answers)
> through the same pipeline, with only plugin files added
> ([decision log](PHASE9_DECISIONS.md), [report](reports/phase9_domains.md)). The UI is
> the *planned* design. Section 11 shows what exists today.

## 1. What the system does

An AI **agent** does a task (in the demo: underwrite a loan application) and submits a
**DecisionProposal**: its proposed decision, the claims it relies on, the evidence it
cites, the tools it called and its rationale.

TrustChain is an **auditor that is independent of the agent**. It does not trust the
proposal. It fetches the evidence itself, reads its own observations from it, checks
every claim against the evidence the claim cites, looks for conflicts and gaps, applies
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
don't fit together (§8).

### Design principles

The code and ADRs refer to these by number.

1. **The audit trail is a byproduct of computation, never a post-hoc narrative.**
   Verdict, confidence and trace come from deterministic code working on structured
   records. An LLM may extract claims from unstructured text and phrase rationales. It
   may not decide, score, or override policy.
2. **Every claim links to evidence, and every piece of evidence has provenance:** source
   ID, timestamp, content hash and extraction method.
3. **Hard policy constraints are enforced by a deterministic policy engine.** Neither the
   agent nor an LLM can override them.
4. **More than yes or no:** the verdict is `ALLOW`, `ALLOW_WITH_WARNINGS`,
   `ESCALATE_TO_HUMAN` or `BLOCK`. The auditor abstains (escalates) when confidence is
   low or conflicts are unresolved, and blocks only an action that violates a hard rule.
5. **Replayable:** same inputs + same component versions ⇒ same verdict. LLM calls are
   temperature 0 and cached; a MockLLM covers tests and offline work.
6. **Learning must be measurable** (calibration curves, source-reliability and
   agent-reliability trajectories), not just claimed.
7. **Every LLM-produced rationale is validated:** every ID it cites must exist in the
   evidence graph.

## 2. The trust boundary

```mermaid
flowchart LR
    subgraph AGENT["Agent side (untrusted)"]
        AG["AI agent<br/>(LLM, model, rules...)"]
        SDK["sdk/<br/>builds DecisionProposal"]
        AG --> SDK
    end

    STORE[("Evidence store<br/>Sources + Evidence<br/>(content-hashed)")]

    subgraph AUD["Auditor side: core/ (domain-agnostic)"]
        direction TB
        RES["Resolve references<br/>(case-scoped)"]
        OBS["Observe<br/>(auditor's own reading)"]
        VER["Verify claims<br/>vs cited evidence"]
        CF["Detect conflicts"]
        POL["Policy engine<br/>(deterministic)"]
        MISS["Check completeness"]
        RISK["Predict<br/>(optional risk model)"]
        CONF["Confidence"]
        DEC["Decide<br/>(gate rules, §7)"]
        TR["AuditTrace<br/>(validated on build)"]
        RES --> OBS --> VER --> CF --> POL --> MISS --> RISK --> CONF --> DEC --> TR
    end

    subgraph PLUG["plugins/ (domain)"]
        PACK["Policy packs<br/>(declarative rules)"]
        ADP["Adapters<br/>(documents → Evidence)"]
    end

    LLM{{"LLM provider<br/>temp 0, cached / MockLLM"}}
    API["api/ (FastAPI)"]
    DB[("Trace store")]
    FB["Feedback loop<br/>Outcome → ErrorAttribution<br/>→ reliability, calibration"]
    SIM["simulator/<br/>(hidden ground truth)"]
    UI["frontend/"]

    SDK -- "DecisionProposal" --> API --> RES
    STORE --> RES
    ADP --> STORE
    PACK -. "rule snapshot" .-> POL
    LLM -. "extract" .-> ADP
    LLM -. "phrase" .-> DEC
    TR --> DB --> API -- "Verdict + trace_id" --> SDK
    SIM -- "case documents" --> ADP
    SIM -- "revealed outcomes" --> FB
    DB --> FB
    FB -. "versioned reliability,<br/>calibration" .-> CONF
    DB --> UI
```

**Reading the diagram:**

- **Solid arrows** carry data. **Dotted arrows** carry configuration or learned parameters.
- **The agent never touches the auditor's internals.** `sdk/` may import only
  `core.contracts`, so an agent built on the SDK can construct proposals and read
  verdicts but cannot call the verifier, the policy engine or the pipeline's stages. A
  test enforces this (ADR-002). The pure functions a trace uses to re-check itself
  (`compute_blockers`, `score_confidence`) are contracts, so anyone can verify a trace;
  running them yields no verdict, and a trace with narrated numbers is rejected.
- **The agent's claims are hypotheses.** The auditor reads the evidence itself (its
  *observations*, `obs_`) and compares. Policy is evaluated only on observations and on
  agent claims that passed verification.
- **The LLM** sits on two side paths only: extraction (an adapter turns text into
  Evidence, `extraction_method = "llm"`) and rationale phrasing. It never decides.
- **The simulator** holds ground truth. No auditor-side package (`core`, `plugins`, `sdk`,
  `api`) may import it; only `demos/` wires it in (ADR-001).

## 3. One audit, step by step

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent (via sdk)
    participant API as api/
    participant AU as Auditor (core)
    participant ST as Evidence store
    participant P as Policy engine
    participant DB as Trace store
    A->>API: DecisionProposal (claims, evidence_refs, tool_calls, rationale)
    API->>AU: audit(proposal)
    AU->>ST: resolve refs within the proposal's case
    ST-->>AU: Sources + Evidence (hash-checked); unknown refs → unresolved_refs
    AU->>AU: observations (obs_) from evidence
    AU->>AU: one ClaimVerification per agent claim
    AU->>AU: conflicts across agent claims + observations; missing info
    AU->>P: usable claims + rule snapshot
    P-->>AU: one PolicyResult per rule
    AU->>AU: prediction, confidence, blockers
    AU->>AU: verdict (gate rules), rationale (citations checked)
    AU->>DB: AuditTrace (immutable)
    API-->>A: Verdict + trace_id
    Note over A,DB: later...
    API->>DB: Outcome, ErrorAttribution (append-only, linked by trace_id)
    DB-->>AU: new versions of source/agent reliability + calibration
```

## 4. The contracts

All contracts live in `core/contracts/` (Pydantic v2). They are frozen, reject unknown
fields, and require timezone-aware timestamps (ADR-005).

```mermaid
classDiagram
    direction LR
    class AuditTrace {
      trace_id: trc_
      proposal_hash
      input_fingerprint
      component_versions
      run: not replayed
      unresolved_refs
    }
    class DecisionProposal {
      id: prop_
      agent_id, agent_version
      task: kind + case_id
      proposed_decision
      evidence_refs: ev_
      rationale
      context
    }
    class Claim {
      id: clm_ agent or obs_ auditor
      field = value
      evidence_ids or derived_from
    }
    class ToolCall {
      id: tc_
      result_source_ids: src_
    }
    class Source {
      id: src_
      case_id
      content_hash
    }
    class Evidence {
      id: ev_
      content + content_hash
      provenance
    }
    class ClaimVerification {
      id: cv_
      status + reason
      layer + method
      citations (quotes)
    }
    class Conflict {
      id: cf_
      resolution
    }
    class MissingInfo {
      id: mi_
      impact
    }
    class PolicyRule {
      id: rule_
      version
    }
    class PolicyResult {
      id: pr_
      status
      effect
    }
    class Prediction {
      id: pred_
    }
    class AuditStep {
      id: step_
      order
      kind
    }
    class Verdict {
      id: vd_
      code
      proposed_decision
      blockers
      warnings
    }
    class ConfidenceBreakdown {
      overall
      method
      escalation_threshold
      components
      calibration
    }
    class Outcome {
      id: out_
      trace_id
    }
    class ErrorAttribution {
      id: ea_
      trace_id
      verdict_game
      proposal_game
      causes
    }

    AuditTrace *-- DecisionProposal
    DecisionProposal *-- Claim : clm_
    DecisionProposal *-- ToolCall
    AuditTrace *-- Source
    AuditTrace *-- Evidence
    AuditTrace *-- Claim : obs_ observations
    AuditTrace *-- ClaimVerification
    AuditTrace *-- PolicyRule : snapshot
    AuditTrace *-- PolicyResult
    AuditTrace *-- Conflict
    AuditTrace *-- MissingInfo
    AuditTrace *-- Prediction
    AuditTrace *-- AuditStep
    AuditTrace *-- Verdict
    Verdict *-- ConfidenceBreakdown
    Outcome ..> AuditTrace : trace_id
    ErrorAttribution ..> AuditTrace : trace_id + node ids
    ErrorAttribution ..> Outcome : outcome_id
```

| Contract | Role |
|---|---|
| `DecisionProposal` | Agent input: `agent_id`, `task`, `proposed_decision`, `claims[]`, `evidence_refs[]`, `tool_calls[]`, `rationale`, `context`. Untrusted; validated only for well-formedness. |
| `Source`, `Evidence` | Store records. Evidence is a verbatim excerpt with provenance (source ID, locator, extraction method, extractor version, time) and a content hash checked on load. |
| `Claim` | `field = value`. `clm_` = agent assertion, `obs_` = auditor observation. Observed (cites evidence) or derived (from same-author claims, by a named derivation). |
| `ClaimVerification` | The auditor's check of one agent claim against the evidence *that claim cites*: `supported`, `contradicted` or `unsupported` (with a coded reason), the `layer` (deterministic / llm) and `method` that decided it, and what it rests on: the auditor's observations or exact quoted spans (ADR-019, ADR-021). |
| `Omission` | A material fact in the case file (per the verification pack) that no agent claim mentions; based on the auditor's observations; blocks approval (ADR-023). |
| `Conflict` | Usable claims of one field that disagree, split into weighed *sides* (claims, value, sources, weight, softmax share); resolved only if the top share wins by the pack's `min_margin` (ADR-026). |
| `MissingInfo` | A field a policy rule needs but the auditor could not establish (`absent`, `unverified`, `disputed`, `uncorroborated`), ranked by the blockers supplying it would clear (`rank`, `would_clear`, `unblocks`, ADR-027). |
| `PolicyRule`, `PolicyResult` | One of five rule kinds (`threshold`, `required_evidence`, `source_requirement`, `human_approval`, `forbidden`; ADR-025) and its evaluation: PASS / FAIL / NOT_EVALUABLE, the claims and evidence it rests on, the subjects it judged, an explanation. |
| `Prediction` | Optional auditor forecast of the outcome (what `Outcome` is compared with). |
| `ConfidenceBreakdown` | How sure the auditor is that the *proposed* decision is correct: an overall score, its `method`, every component with its weight and refs, the source reliabilities used, and `calibration` (`uncalibrated` until outcomes calibrate it; only then is it a probability; ADR-029). |
| `Verdict` | The ruling on the proposed action: gate code, blockers, warnings, confidence, rationale (ADR-032). |
| `AuditTrace` | The bundle of all the above for one audit, plus the reasoning path (`AuditStep`s), any self-consistency samples (re-runs of the agent: ID, hash, decision; ADR-030) and the plain-language `AuditSummary` (cited node IDs, generator, fallback reason; ADR-034). |
| `Outcome`, `ErrorAttribution` | Later, append-only records: what happened, and why it went wrong: the counterfactual replays (coalitions) and the Shapley shares they give, per cause (ADR-041). |

## 5. IDs and cross-references

Every ID is `<prefix>_<body>`. The prefix says what the node is **and who may mint it**
(ADR-003). That is what lets the trace treat agent and auditor references differently.

| Owner | Prefixes | Unique within | Body |
|---|---|---|---|
| Evidence store | `src_` `ev_` | everywhere | content-derived at ingestion |
| Agent | `prop_` (global), `clm_` `tc_` | the proposal | agent's choice; untrusted |
| Policy pack | `rule_` | everywhere, paired with `version` | author's choice (`rule_loan.max_dti`) |
| Auditor | `obs_` `cv_` `pr_` `cf_` `mi_` `pred_` `step_` `vd_` | the trace | `make_id(prefix, *content)` → 16 hex, replay-stable |
| Records | `trc_` `out_` `ea_` / `run_` | everywhere | content-derived / random (`run_` is not replayed) |

- Inside a trace every node ID is unique; the global address of a node is
  `(trace_id, node_id)`. `Outcome` and `ErrorAttribution` use exactly that.
- **Agent references may dangle; auditor references may not** (ADR-006). An agent may
  cite evidence that doesn't exist, or that belongs to another case. Such IDs must be
  listed in `unresolved_refs`, *exactly* (no omissions, no extras), and each one blocks
  approval. Every reference made by the auditor or the store must resolve.
- Resolution is **case-scoped**: a source with a `case_id` must belong to the proposal's
  case, so an agent cannot borrow another applicant's paystub.
- The contracts check the *shape* of IDs only. Hand-written fixtures use readable bodies
  (`ev_paystub_salary`); the engine will use `make_id`.

## 6. The evidence graph

Every record in the trace is a node. Edges are not stored separately: they come from the
ID references inside the nodes, and `AuditTrace.references()` is the single definition.
`core/graph/build_graph()` loads them into a NetworkX `MultiDiGraph` (ADR-017).

| Edge | From → To |
|---|---|
| `asserts`, `references`, `called`, `cites` | proposal → agent claim / evidence / tool call / anything its rationale cites |
| `produced` | tool call → source |
| `excerpt_of` | evidence → source |
| `supported_by`, `derived_from` | claim → evidence, claim → claim |
| `verifies`, `compared_with`, `checked` | verification → agent claim / observation / evidence |
| `evaluates`, `uses` | policy result → rule / claim; prediction → claim |
| `involves`, `resolved_to` | conflict → claim |
| `required_by` | missing info → rule |
| `rests_on`, `judged` | policy result → evidence / proposal, tool call or source a forbidden rule judged |
| `would_clear` | missing info → the blocking findings supplying it would clear |
| `step_input`, `step_output` | step → any node |
| `judges`, `blocked_by`, `warned_by`, `cites`, `weighed` | verdict → proposal / blocker node / warning node / cited node / confidence input |

The example in [`docs/examples/audit_trace.example.json`](examples/audit_trace.example.json),
trimmed to what drives the verdict. The agent proposed APPROVE; the auditor escalated:

```mermaid
flowchart RL
    prop["prop_underwriter_0042<br/>proposes APPROVE"]:::agent
    clmI["clm_income 96k"]:::agent --> evP
    clmE["clm_employment full_time"]:::agent --> ghost["ev_employer_letter<br/>(does not exist)"]:::bad
    prop --> clmI
    prop --> clmE
    evP["ev_paystub_salary"] --> srcP["src_paystub_2026_10"]
    evB["ev_bank_payroll"] --> srcB["src_bank_2026_10"]
    obsS["obs_salary 96k"]:::aud --> evP
    obsP["obs_payroll_credits 4.3k/mo"]:::aud --> evB
    obsB["obs_income_from_bank ~68k<br/>(derived)"]:::aud --> obsP
    cvI["cv_income SUPPORTED"]:::aud --> clmI
    cvI --> obsS
    cvE["cv_employment UNSUPPORTED<br/>(no_resolvable_citation)"]:::aud --> clmE
    cf["cf_income UNRESOLVED"]:::bad --> clmI
    cf --> obsS
    cf --> obsB
    pr["pr_employment_status<br/>NOT_EVALUABLE → escalate"]:::bad
    mi["mi_employment_status<br/>blocking"]:::bad
    vd["vd_app_2026_0042<br/>ESCALATE_TO_HUMAN"]:::bad --> cf
    vd --> pr
    vd --> mi
    vd --> prop
    classDef agent fill:#eef,stroke:#88a
    classDef aud fill:#efe,stroke:#8a8
    classDef bad fill:#fee,stroke:#c66
```

From the verdict you can walk back along the edges to the exact excerpt in a source
document that drove each finding, and see which party asserted what.

### 6.1 The graph in NetworkX: two levels of labels

Each node keeps its fine `kind` (the ID prefix) and gets a coarse `node_type`. Each edge
keeps its fine `relation` and gets a coarse `edge_type`:

| node_type | kinds | | edge_type | from |
|---|---|---|---|---|
| evidence | `src`, `ev` | | `supports` | auditor findings only: the evidence a SUPPORTED verification rests on, observation read from evidence |
| claim | `clm`, `obs` | | `contradicts` | auditor findings only: the evidence a CONTRADICTED verification rests on, conflicts |
| policy | `rule`, `pr` | | `derived_from` | `excerpt_of`, `derived_from`, an observation's `supported_by` |
| verdict | `vd` | | `constrained_by` | `evaluates`, `required_by`, plus claim/verdict → rule per policy result |
| outcome | `out` | | `cites` | what the agent cites (`supported_by` from `clm_`, `references`, rationale) |
| proposal / finding / step | `prop` `tc` / `cv` `cf` `mi` `om` `pred` / `step` | | `structural` | everything else |

`supports`/`contradicts`/`constrained_by` edges are *interpretations* added by the
builder, and each carries `via`: the finding it comes from. The agent can never create
one by citing something: an UNSUPPORTED claim gets none. A verified claim gets them from
the evidence its decision rests on (its quotes, or the evidence behind its observations),
not from every excerpt it cites. The example trace above has them (e.g. `ev_bank_payroll --contradicts--> clm_income` via
`cf_income`).

Queries (`core/graph/queries.py`):

- `lineage(graph, claim, raw=store, registry=...)`: claim → input claims (recursively)
  → evidence (span, extractor) → source (type, issuer, hash, reliability prior) → **raw
  content**, re-read through the span and checked against the excerpt and the source hash.
- `evidence_for_against(graph, claim)`: evidence *for* and *against* (auditor findings
  only), and what the agent *cited* that is not established either way.

### 6.2 The evidence layer

```mermaid
flowchart LR
    RAW["raw record<br/>(text, tool output,<br/>DB row, API response)"] --> AD["format adapter<br/>(plugins/adapters)"]
    AD --> X["Extraction<br/>Source + raw + Evidence<br/>(span per excerpt)"]
    X -->|"re-checked:<br/>raw hash, every span"| ST[("SQLite evidence store<br/>raw_contents, sources, evidence")]
    ST --> RES["auditor: resolve references"]
    RES --> TR["AuditTrace"] --> GR["GraphRepository<br/>trace JSON + graph index"]
    PRI["source priors (YAML)<br/>Beta per source_type"] --> REG["SourceRegistry<br/>(versioned snapshots)"]
    GR --> Q["lineage / for-against"]
    ST -. "raw content" .-> Q
    REG -. "priors" .-> Q
```

- **Adapters** (ADR-015) turn one raw record into one `Source` plus `Evidence` excerpts.
  Every excerpt has a `span` that re-reads it from the raw payload: character offsets for
  text, a JSON Pointer for JSON. IDs are content-derived, and `extracted_at` is injected,
  so replays match.
- **Stores** keep the raw content and re-check every extraction on ingest (all-or-nothing).
  The in-memory and SQLite stores pass one shared conformance suite, and the auditor gives
  identical audits over either.
- **Source reliability** (ADR-016): one `Beta(alpha, beta)` prior per source type, declared
  in YAML, versioned, with an explicit default for undeclared types. These are assumptions,
  not calibrated probabilities, until the feedback phase updates them.
- **Persistence** (ADR-018): the trace JSON is the truth (re-validated on load); the graph
  tables are an index (`verify_index` rebuilds and compares). Outcomes are appended.

## 7. Verdict rules

The auditor **gates** the agent's proposed action; it does not redo the task (ADR-007,
ADR-032). Blockers and warnings are computed from the findings by `compute_blockers()`
and `compute_warnings()`, and the code by `decide_verdict()` (all in
`core/contracts/verdict.py`). The engine's decide stage calls them to build the verdict,
and the trace calls them to check one, so the two can't drift:

| Blocker | Raised by | Level |
|---|---|---|
| `policy_deny` | a failing DENY rule the proposal violates: an APPROVE against a hard field rule, or any failing forbidden rule (tool, source, decision) | **BLOCK** |
| `policy_escalate` | a failing rule whose effect is `escalate` | escalate |
| `policy_not_evaluable` | a NOT_EVALUABLE rule whose effect is `deny` or `escalate` | escalate |
| `unresolved_conflict` | a conflict with no resolution | escalate |
| `claim_outweighed` | a resolved conflict in which an agent claim is on a losing side | escalate |
| `blocking_missing_info` | missing info with impact `blocking` | escalate |
| `claim_contradicted` | an agent claim its own citations contradict | escalate |
| `material_omission` | a material fact no agent claim mentions | escalate |
| `unresolved_reference` | each ID in `unresolved_refs` | escalate |
| `low_confidence` | `confidence.overall < escalation_threshold` | escalate |

| Warning | Raised by |
|---|---|
| `policy_deny_agreed` | a failing hard field rule the proposal agrees with (it denies or escalates) |
| `policy_flag` | a soft rule that failed or could not be evaluated |
| `claim_unsupported` | an agent claim its citations do not establish |
| `llm_only_support` | a claim supported only by the LLM layer |
| `degrading_missing_info` | missing info with impact `degrading` |
| `conflict_resolved` | a conflict settled by source reliability with no agent claim on the losing side |

The verdict must list **exactly** these blockers and warnings; it can neither hide nor
invent one. Then:

- **BLOCK** if any blocker has level BLOCK: the action must not run.
- **ESCALATE_TO_HUMAN** if there is any other blocker: a person decides.
- **ALLOW_WITH_WARNINGS** if there are only warnings: the action may run, with them shown.
- **ALLOW** otherwise.

The `Verdict` contract refuses a code that does not follow from its own blockers and
warnings.

## 8. What validation guarantees

The JSON Schemas in `docs/schemas/` are **generated** from the models, and a test fails
if the committed files drift (ADR-011). JSON Schema can describe shape, not
cross-references, so full validation needs the Python models:

| Check | JSON Schema | Pydantic |
|---|---|---|
| Types, enums, required fields, ranges | ✅ | ✅ |
| ID prefix per field (e.g. `evidence_ids` must be `ev_…`) | ✅ | ✅ |
| Evidence `content_hash` matches content | ❌ | ✅ |
| Proposal well-formed (unique IDs, internal refs, agent may not cite auditor nodes) | ❌ | ✅ |
| `proposal_hash` and `input_fingerprint` bind the trace to its inputs | ❌ | ✅ |
| Node IDs unique; auditor refs resolve; agent refs resolve or are listed exactly in `unresolved_refs` | ❌ | ✅ |
| Sources belong to the proposal's case | ❌ | ✅ |
| Each agent claim verified exactly once, against all its resolvable citations, with same-field observations read from those citations | ❌ | ✅ |
| A reason exactly when UNSUPPORTED; `no_resolvable_citation` exactly when nothing cited resolved; LLM results quote, never observe | ❌ | ✅ |
| Every quote is the verbatim text at its offsets in evidence the verification checked | ❌ | ✅ |
| One omission per material field, never one the agent claimed, based on observations of that field | ❌ | ✅ |
| Policy, prediction and conflict resolution use only observations or SUPPORTED agent claims | ❌ | ✅ |
| One result per snapshotted rule; result effect matches the rule | ❌ | ✅ |
| Policy result evidence = the evidence its claims rest on; field rules cite only claims about their field; forbidden-rule status and subjects recomputed | ❌ | ✅ |
| Confidence breakdown recomputed from the trace: every component's value and refs, the overall, the reliability of exactly the case's source types; an uncalibrated method can't claim calibration; samples are in the input fingerprint | ❌ | ✅ |
| Conflict sides partition its claims; shares = softmax of weights, sorted; resolved ⇔ margin > 0 and ≥ `min_margin`; chosen claim on the top side | ❌ | ✅ |
| One missing item per field; ranks 1..n; `would_clear`, `unblocks` and the order recomputed from the verdict's blockers | ❌ | ✅ |
| Derivations acyclic | ❌ | ✅ |
| Every finding produced by exactly one step; steps ordered; one final DECIDE step outputs the verdict | ❌ | ✅ |
| Verdict blockers and warnings = recomputed ones; the code follows from them (§7); rationale citations exist | ❌ | ✅ |
| Summary: every sentence cited, only nodes of this trace, the verdict and every blocker node cited, exactly the verdict's code named | ❌ | ✅ |
| Outcome/attribution match the trace; blamed nodes exist and fit the error category | ❌ | ✅ |

## 9. Confidence, outcomes and learning

- `ConfidenceBreakdown.overall` is meant to become the auditor's probability that the
  **proposed** decision is correct: a single quantity to calibrate against outcomes,
  including for escalated cases. Until it is calibrated it is a **score**, labelled
  `calibration: uncalibrated`, never shown as a probability (principle 7).
- Method `evidence_product_v1` (ADR-029), each component in [0, 1] with 1 = no doubt:

  | Component | Value | Refs |
  |---|---|---|
  | `claim_support` | credited share of agent claims: deterministic SUPPORTED 1, LLM-only 0.5, else 0 | verifications short of full credit |
  | `source_reliability` | mean over SUPPORTED claims of `1 - prod(1 - prod r_s)` over the claim's independent evidence bases | sources used |
  | `agreement` (optional) | `(k+1)/(n+1)`: share of all runs (original + distinct re-runs) with the proposed decision | none |
  | `conflict` | `prod(1 - severity * (1 - top share))` | conflicts |
  | `completeness` | `1 - sum(impact) / n` (blocking 1, degrading 0.5; n = fields the rules read + other missing fields) | missing items |
  | `policy_flags` | `1 - flagged / rules evaluated` (FAIL with effect FLAG) | flagged results |

  `overall = prod(value ** weight)`: a neutral component changes nothing, doubts
  compound, and a zero with positive weight is decisive. Weights and the escalation
  threshold come from the policy pack's `confidence:` section. The scorer is a pure
  function in `core/contracts/confidence.py`, and `AuditTrace` recomputes the whole
  breakdown, so it is computed, never narrated.
- Self-consistency samples (re-runs of the agent at temperature > 0) are submitted by the
  integration (`@audited(samples=N)`, `POST /audit/sampled`) and only counted by the
  auditor; their hashes are part of the input fingerprint (ADR-030).
- The breakdown also snapshots the **reliability per source type** used (the
  hand-set priors, or the posteriors learned from outcomes since Phase 7) and, later,
  that of the **proposing agent**.
- An **Outcome** arrives later (from the simulator in the demo): the actual value of the
  predicted target, plus optionally revealed true facts.
- **ErrorAttribution** judges both parties: `proposal_correctness` and
  `verdict_correctness`. Comparing them measures what the auditor adds (bad proposals
  caught) and what it costs (good proposals blocked). Blame is split over the brief's
  seven causes, each belonging to a party (source, auditor, policy, agent, chance) and
  pointing only at matching node kinds; weights per concern sum to 1 (see 9.1).
- Both records are append-only and linked by `trace_id`; a trace never changes after the
  verdict (ADR-009). Learned parameters are published as new versions, so every past
  verdict stays replayable.
- **The learning loop** (Phase 7, ADR-037 to ADR-040; full log in
  [PHASE7_DECISIONS.md](PHASE7_DECISIONS.md)): `POST /outcome` -> an outcome adapter
  (plugin) builds the `Outcome` and judges the *proposed* decision -> a `FeedbackRecord`
  keeps predicted (raw score; calibrated probability of the model fitted before this
  outcome) next to actual -> revealed facts are compared with the auditor's per-source
  observations -> each checked source type's Beta posterior is updated (prior +
  counts discounted by 0.98 per check) and a new registry snapshot is saved -> every
  10 judged outcomes the calibrator is refit on the latest 300 (none / Platt /
  isotonic, shrunk toward the base rate). Every update is a `LedgerEntry` with before,
  after and the triggering outcomes, recomputed when loaded, and logged in the
  hash-chained audit log. The calibrated probability is attached to the
  `AuditedDecision`, outside the trace; the gate still uses the raw score.

### 9.1 Error attribution (Phase 8, ADR-041 to ADR-044)

Full log in [PHASE8_DECISIONS.md](PHASE8_DECISIONS.md); evidence in the
[planted-cause report](reports/phase8_attribution.md).

```mermaid
flowchart LR
    J["Judged audit<br/>(regret > 0 or wrong proposal)"] --> F{"Replay unchanged<br/>= stored verdict?"}
    F -- no --> S["skipped (wrong pipeline)"]
    F -- yes --> P["Candidate interventions<br/>evidence:src · missing:field<br/>policy (admissible variant)<br/>threshold (calibrated gate) · agent"]
    P --> G["Every subset replayed<br/>(≤ 6 players, ≤ 64 replays,<br/>partial re-run from the first<br/>stage each change touches)"]
    G --> SH["Exact Shapley shares of<br/>regret removed; residual = noise"]
    SH --> R["ErrorAttribution<br/>(recomputes itself) → log"]
    R --> A["Report by cause, source, agent<br/>+ recommendations (advisory)"]
```

- **Regret** is the unit: 1 for an executed wrong decision, 0.5 for a needless block,
  0.1 for a needless escalation (per domain, `plugins/attribution/`); escalations a
  hard rule mandates are not errors.
- **Interventions** are made through the pipeline's own inputs: excerpts rewritten via
  the verification pack's field map, rule sets with one rule changed, the confidence
  threshold, the proposal. The verdict of each replay comes from the same stages that
  made the original one.
- **Policy variants** count only if admissible on the *other* judged audits (expected
  regret in a simulator, realized regret with a z test in production).
- **Reference modes:** `simulator_truth` (all true facts, true probabilities, agent
  replay hook and a reference agent; lives in `demos/`, never in core) and `production`
  (only revealed facts; agent errors read from the trace).
- **Judging a counterfactual proposal** (Phase 9, ADR-046): the audited proposal keeps
  its recorded judgement. Any other proposal (an agent re-run, a reference agent's) is
  judged by content through the outcome adapter's optional `judge_proposal`
  (`ContentJudge`), for actions whose correctness lies in what they say (an answer sent
  to a customer). Without it, the proposal is judged by its decision, as in Phase 8.

## 10. Determinism, replay and the audit log

- Auditor IDs are content-derived (`make_id`), so the same inputs produce the same IDs.
- `proposal_hash` covers the proposal exactly as submitted. `input_fingerprint` covers
  the proposal hash plus every resolved source's ID and content hash, and the content
  hashes of any self-consistency samples.
- `component_versions` names everything on the auditor side whose change could change the
  verdict: auditor, policy pack, verifier, verification pack, source priors, confidence
  method, extractor, risk model, LLM, summarizer.
- `run` (run ID, start/finish time) is the only part allowed to differ between replays;
  `AuditTrace.replay_view()` excludes it (ADR-010).
- **Stored artifacts (ADR-033).** The pipeline writes the inputs and every stage's output
  and step to an artifact store as hashed canonical JSON; the trace assembler builds the
  trace only from those records, after checking each against its hash and the receipt
  the pipeline kept.
- **Replay (ADR-036).** `core.replay.replay` re-runs an audit from its trace: evidence
  from the trace (or the live store), recorded samples, LLM answers from the cache only.
  It refuses a pipeline with other component versions, and otherwise reports IDENTICAL
  or the first stage that diverged. `python -m cli replay --db F --all` does this for a
  database, rebuilding the auditor from the shipped plugins by version.
- **Audit log (ADR-035).** Each stored trace and outcome gets an entry in `audit_log`,
  chained by hashes over the exact stored bytes; triggers refuse UPDATE and DELETE.
  `python -m cli verify --db F [--expect-head H]` checks the chain, every record,
  coverage and re-validation; an anchor `H` kept elsewhere also catches truncation.

## 11. Layout and status

```
core/contracts/      ✅ Phase 0: Pydantic contracts, ID scheme, hashing, schema export
                        Phase 1: AuditedDecision, shared compute_blockers(), external_refs()
                        Phase 2: Provenance.span (CharSpan / JsonPointerSpan), BetaPrior
                        Phase 5: confidence scorer + calibration label, SelfConsistency,
                        AuditRequest, lineage (claim_evidence, claim_bases)
                        Phase 6: gate verdict, warnings, decide_verdict(), AuditSummary
                        Phase 7: OutcomeReport, FeedbackRecord, BetaState, calibration
                        math + CalibrationModel, LedgerEntry, CalibratedConfidence
                        Phase 8: ErrorAttribution (games, coalitions, causes), regret
core/engine/         ✅ Phase 1: staged pipeline, AuditContext, case-scoped evidence store;
                        Phase 6: per-stage artifact store (memory / SQLite)
core/engine/stages/  ⏳ real: resolve (+ case-file sweep), observe, verify, omissions,
                        conflicts, policy, missing info, confidence, decide (verdict
                        rules), trace assembly from stored artifacts + summary;
                        predict is not in the pipeline yet
core/explain/        ✅ Phase 6: template and LLM summarizers (validated citations)
core/ledger/         ✅ Phase 6: hash-chained audit log, verify_log; Phase 7: feedback +
                        learning entries
core/feedback/       ✅ Phase 7: outcome adapter protocol, source checks, LearningLoop
                        (Beta reliability with forgetting, rolling calibration, ledger);
                        Phase 9: optional ContentJudge (judge a proposal by content)
core/replay/         ✅ Phase 6: replay from a trace, divergence report
core/attribution/    ✅ Phase 8: counterfactual runner, policy variants + backtest, Shapley
                        engine (truth / production references), store, reports;
                        Phase 9: counterfactual proposals judged via ContentJudge
core/verification/   ✅ Phase 3: packs, matchers, observations + derivations, layered
                        verifier, omissions, LLM layer (provider, cache, MockLLM,
                        citation validator, entailment), lexical baseline
core/conflicts/      ✅ Phase 4: sides, reliability weighting, margin-based resolution
core/policy/         ✅ Phase 4: policy packs + registry, rule evaluation per world,
                        missing information and its ranking
core/evidence/       ✅ Phase 2: adapter protocol, span checks, SQLite store, SourceRegistry
core/graph/          ✅ Phase 2: build_graph, lineage, for/against, render, GraphRepository
core/storage/        ✅ Phase 2: one SQLite database (SQLAlchemy Core tables)
plugins/policy_packs ✅ Phase 4: expense.yaml, loan.yaml (all five rule kinds);
                        Phase 5: confidence threshold + weights;
                        Phase 9: refund.yaml, code_review.yaml, support_qa.yaml
plugins/adapters     ✅ Phase 2: text document, tool output, DB row, API response;
                        Phase 9: case-file adapters (refund, code review, support)
plugins/source_priors ✅ Phase 2: Beta priors per source type (expense.yaml; Phase 4: loan.yaml;
                        Phase 9: refund, code_review, support_qa)
plugins/verification_packs ✅ Phase 3: expense.yaml, loan.yaml (field maps, tolerances, materiality);
                        Phase 9: refund, code_review, support_qa
plugins/llm          ✅ Phase 3: AnthropicProvider (optional [llm] extra)
plugins/outcomes     ✅ Phase 7: loan_repayment, revealed_decision outcome adapters;
                        Phase 9: refund_resolution, change_outcome, answer_feedback
plugins/attribution  ✅ Phase 8: regret costs, variant families, admissibility (loan, expense);
                        Phase 9: refund, code_review, support_qa
sdk/                 ✅ Phase 1: @audited, InProcessAuditor, HttpAuditor (imports only core.contracts);
                        Phase 5: @audited(samples=N) re-runs for self-consistency
api/                 ✅ Phase 1: FastAPI app, POST /audit, GET /health;
                        Phase 5: POST /audit/sampled; Phase 6: with a repository, every
                        audit stored and logged, GET /traces/{id}, GET /log/verify;
                        Phase 7: POST /outcome, GET /learning/*, learned reliability +
                        calibrated confidence on every audit; Phase 8: /attribution/*
cli/                 ✅ Phase 6: python -m cli verify / replay (Phase 7: learned priors);
                        Phase 8: attribute (--save, --report, --verify)
demos/               ✅ Phase 1: mock agent + skeleton demo; Phase 2: evidence-layer demo;
                        Phase 3: claim-verification demo; Phase 4: policy demo;
                        Phase 5: confidence demo; Phase 6: verdict + log + replay demo;
                        Phase 7: longitudinal learning run + generated report;
                        Phase 8: loan agents (+ a buggy version), planted-cause run;
                        Phase 9: three domains (correct + canary agents), one pipeline,
                        plugin table + generated report
evals/               ✅ Phase 3: labelled claim-verification set, runner, generated report
simulator/           ✅ Phase 7: loan world with hidden ground truth, a degrading source;
                        Phase 8: planted-cause loan world (risk cliff, hidden risk);
                        Phase 9: refund, code-review and support worlds (hidden truth,
                        delayed and partial outcomes, a source that degrades)
frontend/            ⏳ trace and evidence-graph viewer
docs/                ✅ this file, DECISIONS.md, PHASE4/5/6/7/8/9_DECISIONS.md, schemas/, examples/,
                        reports/
tests/               ✅ contracts, engine, evidence, verification, conflicts, policy, confidence, evals,
                        feedback, attribution, simulator,
                        explain, ledger, replay, graph, plugins, storage, sdk, api, cli, demos,
                        layout and dependency rules
```

### The pipeline (ADR-013)

```mermaid
flowchart LR
    P["DecisionProposal"] --> R["resolve references<br/>+ sweep case file"]
    R --> O["observe<br/>(field map + derivations)"] --> V["verify claims<br/>(3 layers)"]
    V --> OM["omissions"] --> C["conflicts<br/>(reliability vote)"] --> PO["policy<br/>(per world)"]
    PO --> M["missing info<br/>(ranked)"] --> CO["confidence<br/>(uncalibrated product)"] --> D["decide<br/>(verdict rules)"]
    D --> T["trace assembler<br/>(from stored artifacts,<br/>+ summary, validates)"] --> AD["AuditedDecision"]
```

Every stage implements `run(AuditContext) -> StageOutput`. The pipeline checks the
order and slot ownership when it is built, and records one `AuditStep` per stage from
what the stage returned. The trace assembler records no step; building the `AuditTrace`
runs every check in §8.

Dependency direction (enforced by `tests/test_architecture.py`):
`core → nothing internal`; `plugins → core`; `sdk → core.contracts`;
`api → core, plugins`; `cli → core, plugins`; `evals → core, plugins`;
`simulator → core.contracts`. None of `core`, `plugins`, `sdk`, `api`, `cli`, `evals` may
import `simulator`. Inside `core`,
`core.verification`, `core.conflicts` and `core.policy` hold the logic and never import
`core.engine`; the stages that run them live in `core/engine/stages/`.
