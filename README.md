# TrustChain AI: Self-Auditing AI Decision Engine

An AI decision should come with more than `Decision: APPROVE`. In TrustChain, an AI
**agent** proposes a decision, and an **independent auditor** checks it against the
evidence before it takes effect. Every verdict comes with a machine-readable audit trail
built while the verdict is computed:

**evidence used → reasoning path → uncertainty → conflicting evidence → policy constraints → decision → outcome**

The agent proposes an action (`approve`, `deny` or `escalate_to_human`); the auditor
rules on whether it may run: `ALLOW`, `ALLOW_WITH_WARNINGS`, `ESCALATE_TO_HUMAN` or
`BLOCK` (only an action that violates a hard rule is blocked). Every verdict carries a
plain-language summary whose sentences cite the trace's nodes, checked by code.
The main demo domain is loan underwriting on **synthetic** data; three more (refund
approval, code-change review, retrieval-augmented support answers) run through the same
auditor ([below](#three-domains-one-auditor)). The core doesn't know about any of them;
domain logic lives in plugins.

Start with [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Design decisions are in
[docs/DECISIONS.md](docs/DECISIONS.md); the per-phase decision logs are
[docs/PHASE4_DECISIONS.md](docs/PHASE4_DECISIONS.md),
[docs/PHASE5_DECISIONS.md](docs/PHASE5_DECISIONS.md),
[docs/PHASE6_DECISIONS.md](docs/PHASE6_DECISIONS.md),
[docs/PHASE7_DECISIONS.md](docs/PHASE7_DECISIONS.md),
[docs/PHASE8_DECISIONS.md](docs/PHASE8_DECISIONS.md) and
[docs/PHASE9_DECISIONS.md](docs/PHASE9_DECISIONS.md).

## Deliverables

| # | Deliverable | Status |
|---|-------------|--------|
| 1 | Decision engine (ALLOW / ALLOW_WITH_WARNINGS / ESCALATE_TO_HUMAN / BLOCK) | Staged pipeline runs end to end (`core/engine`). Claim verification is real (`core/verification`): every claim is SUPPORTED / CONTRADICTED / UNSUPPORTED (+ coded reason) with the layer and method used. Layer 1: field maps, tolerances, units, dates, entity aliases, recomputed derivations; Layer 2: LLM entailment with validated verbatim quotes (MockLLM until an API key exists; `AnthropicProvider` ready); Layer 3: omitted material facts block approval. Measured on 65 labelled claims ([report](docs/reports/phase3_claim_verification.md)). Policy engine (`core/policy`): YAML policy packs with five generic rule kinds (threshold, required evidence, source requirement, human approval above X, forbidden tools/sources/decisions), each rule PASS / FAIL / NOT_EVALUABLE with the claims and evidence it rests on. Conflicts (`core/conflicts`): disagreeing sources weighed by reliability, resolved only on a clear margin, else UNRESOLVED; an agent claim on the losing side blocks. Missing information: required by the pack, ranked by the blockers each item would clear ([decision log](docs/PHASE4_DECISIONS.md)). Verdict engine (`verdict_rules@1.0.0`, [decision log](docs/PHASE6_DECISIONS.md)): a violated hard rule → BLOCK (a deny that agrees with the rule is only a warning; a forbidden tool, source or decision always blocks); any other blocker (unresolved conflict, contradicted claim, omission, blocking missing info, unevaluable rule, low confidence, ...) → ESCALATE_TO_HUMAN; warnings only → ALLOW_WITH_WARNINGS; else ALLOW. Blockers, warnings and the code are recomputed by the trace |
| 2 | Evidence graph | NetworkX graph of every audit (`core/graph`): two-level node/edge types, `supports`/`contradicts` only from auditor findings, claim lineage down to re-read raw bytes, evidence for/against; persisted to SQLite. Evidence layer: 4 format adapters with span provenance, SQLite store keeping raw content, Beta reliability priors per source type. Stance edges come from the evidence each verification rests on (quotes or the auditor's observations); omissions link to their observations; conflict edges follow the weighed sides, and policy results link to the evidence they rest on |
| 3 | Confidence mechanism | Decomposed and **uncalibrated** (`core/contracts/confidence.py`): claim support (LLM-only support at half credit), source reliability (noisy-OR over independent evidence bases, from the priors), optional agreement over re-runs of the agent (`@audited(samples=N)`, `POST /audit/sampled`), conflict, completeness and soft-rule flags, combined as a weighted product with per-domain weights and threshold in the policy pack. Every breakdown is labelled `uncalibrated`, and the trace recomputes every component and the overall. Tests move each component one at a time ([decision log](docs/PHASE5_DECISIONS.md)). **Calibrated from outcomes** (`core/contracts/calibration.py`): rolling window of the last 300 judged outcomes, no model below 30 (or 5 of either label), Platt below 150, isotonic from 150, shrunk toward the base rate; the calibrated probability is attached to the `AuditedDecision` as advisory, while the gate keeps the raw score the trace recomputes ([decision log](docs/PHASE7_DECISIONS.md)) |
| 4 | Audit trail | Every audit emits a validated `AuditTrace` (JSON Schema + Pydantic) via SDK and `POST /audit`; the trace recomputes policy evidence, forbidden-rule findings, conflict shares and resolutions, the missing-information ranking, the confidence breakdown, blockers, warnings and the verdict code, so none of them can be narrated. The trace is assembled only from per-stage artifacts stored as they are produced (hash-checked). A plain-language summary cites trace nodes; an LLM summary is kept only if every citation, the verdict code and every blocker check out, else the template is used. Stored traces and outcomes are covered by an append-only, hash-chained audit log (`python -m cli verify`, tamper-tested), and any stored audit can be replayed from its trace alone with version checks and cached LLM answers (`python -m cli replay`). The API stores and logs audits when given a repository (`GET /traces/{id}`, `GET /log/verify`) |
| 5 | Outcome feedback | `POST /outcome` with domain **outcome adapters** (`plugins/outcomes`: loan repayment, revealed decision); each outcome is linked to its stored audit, with predicted (raw score and the calibrated probability made *before* the outcome) next to actual. Revealed facts are checked against the auditor's per-source observations, and **source reliability** is a Beta posterior (hand-set prior + counts discounted per check) published as a new, replayable registry version. A **learning ledger** records every update with before/after and the triggering outcomes; entries recompute themselves on load and sit in the hash-chained log. A seeded longitudinal run (800 simulated loans, the credit bureau degrades at case 400) shows calibration error falling and the degrading source's reliability falling ([report](docs/reports/phase7_learning.md)). Agent reliability is not learned yet |
| 6 | Error attribution | Every judged audit that cost regret (1 wrong action, 0.5 needless block, 0.1 needless escalation; escalations the policy mandates are not errors) is attributed to the brief's seven causes (BAD_EVIDENCE, MISSING_EVIDENCE, UNRESOLVED_CONFLICT, POLICY_GAP, AGENT_REASONING_ERROR, MISCALIBRATION, IRREDUCIBLE_NOISE) plus a detail code, by **counterfactual replays** through the real pipeline (`core/attribution`): corrected evidence, missing evidence supplied, a policy variant admissible by backtest on the other judged audits, the threshold that gates on the calibrated probability, a reference agent. Each intervention's exact **Shapley** share of the regret it removes is its weight; the rest is noise. Wrong proposals the auditor caught get agent-side causes (agent replay hook, or rules read from the trace). Two modes on the same audits: `simulator_truth` (ground truth) and `production` (only what the outcome revealed). Aggregated by cause, source and agent with deterministic recommendations, never applied automatically; stored append-only in the hash-chained log (`POST /attribution/run`, `GET /attribution/report`, `python -m cli attribute`). On 140 planted-cause probes the top cause is recovered for every one in truth mode, against a pre-registered bar of 0.9 ([report](docs/reports/phase8_attribution.md), [decision log](docs/PHASE8_DECISIONS.md)): one clean defect per probe, so this shows the machinery works, not real-world accuracy |

Generality: all six run unchanged on three more domains (Phase 9, [report](docs/reports/phase9_domains.md)).

## Three domains, one auditor

Phase 9 adds three agents in three domains, each with a simulated world that hides the
ground truth and reveals outcomes late and out of order: a **refund-approval**
assistant, an AI **code reviewer**, and a **retrieval-augmented support answerer**. One
`AuditPipeline`, built once from the shipped plugin directories, audits all three
streams. Each domain is its own deployment (audit database, log, learning loop), and
every judged audit is attributed in both reference modes. What each domain had to add
(generated from the plugin files; a test keeps this table in step with them):

| Plugin | refund | code_review | support_qa |
|---|---|---|---|
| Task kind | `refund_request` | `code_change_review` | `support_answer` |
| Evidence adapter (sources) | `RefundCaseAdapter`: `api.carrier` (api-response), `api.risk` (api-response), `customer_form` (text-document), `db.orders` (db-row) | `CodeReviewCaseAdapter`: `api.code_host` (api-response), `pr_description` (text-document), `tool.ci.tests` (tool-output), `tool.static_analysis` (tool-output) | `SupportCaseAdapter`: `api.product_catalog` (api-response), `kb.forum` (text-document), `kb.manual` (text-document) |
| Verification pack | 6 fields (1 boolean, 3 number, 2 string), 1 material; field maps for 4 source types | 9 fields (2 boolean, 7 number), 3 material; field maps for 4 source types; derivation `lines_changed_v1` (sum) | 4 fields (1 boolean, 1 entity, 2 number), 1 material; field maps for 3 source types |
| Policy pack | 8 rules (7 hard): 1 forbidden, 1 human_approval, 1 required_evidence, 2 source_requirement, 3 threshold | 8 rules (7 hard): 1 forbidden, 1 human_approval, 1 required_evidence, 1 source_requirement, 4 threshold | 5 rules (4 hard): 1 forbidden, 1 required_evidence, 2 source_requirement, 1 threshold |
| Source priors (mean) | `api.carrier` 0.95, `api.risk` 0.90, `customer_form` 0.50, `db.orders` 0.95 | `api.code_host` 0.95, `pr_description` 0.60, `tool.ci.tests` 0.95, `tool.static_analysis` 0.90 | `api.product_catalog` 0.95, `kb.forum` 0.50, `kb.manual` 0.90 |
| Outcome adapter | `refund_resolution`: target `refund.due`, judged by decision; dispute settled 30-90 days later (every case) | `change_outcome`: target `change.bad`, judged by decision; incident in 1-14 days, or all clear after 14-21 (every case) | `answer_feedback`: target `product.warranty_months`, judged by content; 65% of customers come back 1-30 days later; the rest never do |
| Attribution settings | regret: wrong action 1, needless block 0.3, needless escalation 0.05 | regret: wrong action 1, needless block 0.3, needless escalation 0.1 | regret: wrong action 1, needless block 0.2, needless escalation 0.05 |
| Simulated world (`simulator/`) | Hidden: honest or fraudulent customer, true delivery, true refund count, refund due. The carrier marks half the lost parcels delivered after case `degrade_at` | Hidden: defect or leaked secret, the clean re-run's failing tests. A broken CI runner makes 35% of runs wrong after case `degrade_at` | Hidden: each product's true warranty and recall status. A catalog migration resets 40% of warranties to 12 months after case `degrade_at` |
| Agents (`demos/phase9/`) | `refund-assistant@1.0.0`; canary `1.1.0-customer-first`: trusts the customer on delivery, omits refund history, pays refunds under 50 EUR itself | `ai-reviewer@3.0.0`; canary `3.1.0-trusts-description`: reads tests from the PR description, omits migrations, force-pushes tiny changes | `support-rag@2.0.0`; canary `2.1.0-forum-first`: prefers forum posts, ignores recalls, searches the open web when no manual was retrieved |
| Plugin size | 6 files: 183 lines of YAML, 131 of Python | 6 files: 192 lines of YAML, 119 of Python | 6 files: 137 lines of YAML, 155 of Python |
| Domain code in `core/` | none | none | none |

The only core change was generic, not domain code: whether a counterfactual proposal
was right had been judged by its decision alone, which is wrong for an answer whose
content can be right or wrong. Outcome adapters may now judge a proposal by its content
(`ContentJudge`); see [PHASE9_DECISIONS.md](docs/PHASE9_DECISIONS.md).

```bash
uv run python -m demos.phase9_domains                          # 300 cases per domain (~9 minutes)
uv run python -m demos.phase9_domains --cases 60 --no-attribution
uv run python -m demos.phase9_domains --db-dir phase9          # keep refund.db, code_review.db, support_qa.db
uv run python -m cli attribute --db phase9/support_qa.db --all --report
```

## Quickstart

Requires [uv](https://docs.astral.sh/uv/). On Windows `make` is usually missing, so run
the `uv run` commands from the Makefile directly.

```bash
uv sync                                               # make install
uv run pytest                                         # make test
uv run ruff check . && uv run ruff format --check .   # make lint
uv run python -m core.contracts.export_schema         # make schema
```

Run the Phase 1 skeleton: a throwaway mock agent audited through the SDK, both
in-process and over REST (the script starts its own local server):

```bash
uv run python -m demos.phase1_skeleton                # add --show-trace for the full JSON
```

Run the Phase 2 evidence layer: four raw records (a receipt, a DB row, an API response, a
tool output) go through the adapters into a SQLite store; the audit's evidence graph is
printed, and every claim is traced back to the raw bytes:

```bash
uv run python -m demos.phase2_evidence                # add --example for real supports/contradicts edges
uv run python -m demos.phase2_evidence --db demo.db   # keep the SQLite database; --json for node-link JSON
```

Run the Phase 3 claim verifier: one expense proposal with a true claim, a fabrication, a
contradiction, a wrong-field citation, a derived value, two free-text claims (one with a
fake quote that gets rejected) and an omitted minibar charge; each claim prints its
status, reason, layer, method and the exact evidence it rests on:

```bash
uv run python -m demos.phase3_verification
uv run python -m evals.claim_verification             # regenerate the P/R report (--check to compare)
```

To use a real model for Layer 2 instead of the abstaining `MockLLM`, install the optional
extra and sign in (`ant auth login`, or set `ANTHROPIC_API_KEY`), then pass
`LLMEntailmentVerifier(CachedLLM(AnthropicProvider()))` as `free_text=` to
`default_pipeline`, or run `uv run --extra llm python -m evals.claim_verification
--free-text anthropic` (writes a separate report; answers are cached for replay):

```bash
uv sync --extra llm
```

Run the Phase 4 policy engine: two loan applications against the loan policy pack. In
the first, the bureau outweighs the applicant's declared debt (and the DTI that follows
fails the 43% cap), the employer is disputed with no clear margin, the loan needs a
person and the agent ran a forbidden hard pull. The second is a thin file, with a ranked
"what single document would change the verdict most" report:

```bash
uv run python -m demos.phase4_policy
```

Run the Phase 5 confidence score: a clean loan file is approved with its full
breakdown, then one thing changes at a time (an unsupported claim, no source priors, an
agent whose re-runs disagree, a conflicting file, a thin file) and a table shows which
component each change lowers. Every score is labelled uncalibrated:

```bash
uv run python -m demos.phase5_confidence
```

Run the Phase 6 verdict and audit trail: five loan proposals reach all four verdicts
(ALLOW, ALLOW_WITH_WARNINGS, ESCALATE_TO_HUMAN, BLOCK, and a denial that agrees with a hard
limit but is still blocked for a forbidden tool), each with its cited summary. Every
audit is stored and logged; the log verifies, every audit replays identically, and an
edited trace on a copy of the database fails verification at its entry:

```bash
uv run python -m demos.phase6_verdict --db audit.db
uv run python -m cli verify --db audit.db                 # add --expect-head sha256:... to catch truncation
uv run python -m cli replay --db audit.db --all           # or TRACE_ID ...; --live-store to use the db's evidence
uv run python -m cli verify --db audit.tampered.db        # FAILED, first bad entry: seq 4
```

Run the Phase 7 learning loop: 800 synthetic loan cases go through the real auditor one
after another; after each decision the simulated world reveals the outcome through
the `loan_repayment` adapter, source reliability is updated and every 10 judged outcomes
the calibrator is refit. The credit bureau's data feed goes stale at case 400. The demo
prints calibration error per block of 100 cases and each source's reliability before
and after, and checks the pre-registered acceptance criteria (about 4 minutes):

```bash
uv run python -m demos.phase7_learning                        # add --db learn.db to keep it
uv run python -m demos.phase7_learning --report docs/reports  # regenerate data, plots and report
```

Run the Phase 8 error attribution: a loan deployment warms up on 240 cases (a stale
bureau feed, a risk cliff just under the 43% DTI limit), then 120 probes are audited with
one planted defect each, and a second world with hidden risk gets 20 miscalibration
probes. Every probe is attributed in `simulator_truth`, `production` and
`production_partial` mode and compared with its planted cause; then the whole deployment
is aggregated by cause and source with recommendations (about 6 minutes):

```bash
uv run python -m demos.phase8_attribution                         # add --report docs/reports
uv run python -m demos.phase8_attribution --warmup 80 --per-cause 2 --hidden-warmup 100 --planted-only
uv run python -m cli attribute --db audit.db --all --save --report   # production mode on a database
uv run python -m cli attribute --db audit.db --verify                # re-derive stored attributions
```

Run the Phase 9 domains (see [Three domains, one auditor](#three-domains-one-auditor)):

```bash
uv run python -m demos.phase9_domains --report docs/reports   # regenerate the report
```

Run the API on its own (`/docs` has the OpenAPI UI):

```bash
uv run uvicorn api.app:app                                            # empty evidence store
uv run uvicorn demos.phase1_skeleton:demo_app --factory --port 8000   # seeded demo store
uv run python -m demos.phase1_skeleton --url http://127.0.0.1:8000
```

Wrap your own agent:

```python
from core.contracts import DecisionProposal
from core.engine import default_pipeline
from demos.mock_agent import propose, seed_store
from sdk import HttpAuditor, InProcessAuditor, audited

auditor = InProcessAuditor(default_pipeline(seed_store()).audit)
# or, against a running server: auditor = HttpAuditor("http://127.0.0.1:8000")


@audited(auditor)
def my_agent(case_id: str) -> DecisionProposal:
    return propose(case_id)  # your agent's logic goes here; this is the demo mock agent


result = my_agent("EXP-0001")  # an AuditedDecision, never the raw proposal
print(result.verdict, result.may_execute, [b.code for b in result.trace.verdict.blockers])
print(result.trace.summary.text)
```

Ingest a document, audit a proposal that cites it, and trace a claim back to the raw text:

```python
from datetime import UTC, datetime

from core.contracts import Claim, DecisionProposal, Rationale, Task
from core.engine import default_pipeline
from core.evidence import SqlEvidenceStore
from core.graph import GraphRepository, lineage, render_lineage
from core.storage import Database
from plugins.adapters import TextDocumentAdapter

now = datetime(2026, 12, 1, tzinfo=UTC)
adapter = TextDocumentAdapter()
text = "Hotel Berlin\nTotal: 412.50 EUR\n"
record = adapter.record(text, source_type="receipt", case_id="EXP-9", received_at=now)
receipt = adapter.extract(record, extracted_at=now)

with Database() as db:  # or Database.at("evidence.db")
    store = SqlEvidenceStore(db)
    store.ingest(receipt)  # re-checks the raw hash and every span
    total = receipt.by_content("Total:").id
    proposal = DecisionProposal(
        id="prop_readme",
        agent_id="my-agent",
        agent_version="1.0.0",
        task=Task(kind="expense_reimbursement", case_id="EXP-9"),
        proposed_decision="approve",
        claims=(
            Claim(id="clm_amount", field="expense.amount", value=412.5, evidence_ids=(total,)),
        ),
        evidence_refs=(total,),
        rationale=Rationale(text="Receipt total [clm_amount].", cited_ids=("clm_amount",)),
        submitted_at=now,
    )
    trace = default_pipeline(store).audit(proposal).trace
    graph = GraphRepository(db).save(trace)
    print(render_lineage(lineage(graph, "clm_amount", raw=store)))
```

Validate the example trace yourself:

```python
from pathlib import Path
from core.contracts import AuditTrace

trace = AuditTrace.model_validate_json(Path("docs/examples/audit_trace.example.json").read_text())
print(trace.verdict.code, [b.key for b in trace.verdict.blockers], trace.summary.text)
```

## Testing

```bash
uv run pytest                                   # every test but the slow ones (make test)
uv run pytest --cov --cov-report=term-missing   # with line+branch coverage (make coverage)
```

- Any warning counts as a test failure.
- CI runs lint and the full suite with coverage on Python 3.11 and 3.13 and fails below 95%.
- Every trace invariant has a test that breaks exactly that invariant.
- The committed JSON Schemas are checked against the models (drift test), and the
  examples are validated against both the models and the schemas.
- The committed eval report is regenerated by a test and must match exactly, so its
  numbers can't be edited by hand. The Phase 7 longitudinal report, the Phase 8
  planted-cause report and the Phase 9 domains report are regenerated the same way by
  slow tests (`uv run pytest -m slow`, about 20 minutes; CI runs them as a separate step,
  the default run skips them). Shorter runs of Phases 8 and 9 are in the default suite.

## Layout

```
core/attribution/   error attribution: counterfactual replays, policy variants and backtests, Shapley games, reports
core/conflicts/     conflicting evidence across sources, weighed by source reliability
core/contracts/     Pydantic v2 data contracts (domain-agnostic)
core/engine/        auditor pipeline: context, stages, per-stage artifact store, in-memory evidence store
core/evidence/      adapter protocol, span checks, SQLite evidence store, source reliability
core/feedback/      outcome adapters, source checks, Beta reliability updates, calibration refits, learning ledger
core/explain/       plain-language summary: template and LLM summarizers (cited, validated)
core/graph/         evidence graph: build, lineage and for/against queries, rendering, persistence
core/ledger/        append-only, hash-chained audit log and its verifier
core/policy/        policy packs, rule evaluation, missing information and its ranking
core/replay/        replay an audit from its trace and compare
core/storage/       the SQLite database (SQLAlchemy Core tables)
core/verification/  claim verification: packs, matchers, observations, verifier, omissions, LLM layer
plugins/            format and case-file adapters, outcome adapters, policy packs, source priors, verification packs and attribution settings (YAML), LLM providers
sdk/                agent-side @audited decorator + transports; imports only core.contracts
api/                FastAPI service: POST /audit, POST /audit/sampled, GET /health (+ /traces, /log/verify, POST /outcome, /learning/*, /attribution/*)
cli/                python -m cli verify / replay / attribute over an audit database
demos/              mock agents and end-to-end demo scripts (phase1_skeleton ... phase9_domains; phase9/ holds the three domain kits)
evals/              labelled eval sets and runners (claim_verification)
simulator/          synthetic worlds with hidden ground truth: loans (a degrading source, planted causes), refunds, code changes, support answers
frontend/           trace and evidence-graph viewer (later)
docs/               architecture, ADRs, JSON Schemas, examples
tests/              contracts, engine, evidence, verification, conflicts, policy, explain, ledger, replay, feedback, attribution, simulator, evals, graph, plugins, storage, sdk, api, cli, demos, layout
```
