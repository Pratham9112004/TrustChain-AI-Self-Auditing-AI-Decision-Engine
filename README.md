# TrustChain AI: Self-Auditing AI Decision Engine

An AI decision should come with more than `Decision: APPROVE`. In TrustChain, an AI
**agent** proposes a decision, and an **independent auditor** checks it against the
evidence before it takes effect. Every verdict comes with a machine-readable audit trail
built while the verdict is computed:

**evidence used → reasoning path → uncertainty → conflicting evidence → policy constraints → decision → outcome**

The auditor returns one of three verdicts: `APPROVE`, `DENY` or `ESCALATE_TO_HUMAN`.
The demo domain is loan underwriting on **synthetic** data. The core doesn't know about
loans; domain logic lives in plugins.

Start with [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Design decisions are in
[docs/DECISIONS.md](docs/DECISIONS.md); the per-phase decision logs are
[docs/PHASE4_DECISIONS.md](docs/PHASE4_DECISIONS.md) and
[docs/PHASE5_DECISIONS.md](docs/PHASE5_DECISIONS.md).

## Deliverables

| # | Deliverable | Status |
|---|-------------|--------|
| 1 | Decision engine (APPROVE / DENY / ESCALATE_TO_HUMAN) | Staged pipeline runs end to end (`core/engine`). Claim verification is real (`core/verification`): every claim is SUPPORTED / CONTRADICTED / UNSUPPORTED (+ coded reason) with the layer and method used. Layer 1: field maps, tolerances, units, dates, entity aliases, recomputed derivations; Layer 2: LLM entailment with validated verbatim quotes (MockLLM until an API key exists; `AnthropicProvider` ready); Layer 3: omitted material facts block approval. Measured on 65 labelled claims ([report](docs/reports/phase3_claim_verification.md)). Policy engine (`core/policy`): YAML policy packs with five generic rule kinds (threshold, required evidence, source requirement, human approval above X, forbidden tools/sources/decisions), each rule PASS / FAIL / NOT_EVALUABLE with the claims and evidence it rests on. Conflicts (`core/conflicts`): disagreeing sources weighed by reliability, resolved only on a clear margin, else UNRESOLVED; an agent claim on the losing side blocks. Missing information: required by the pack, ranked by the blockers each item would clear ([decision log](docs/PHASE4_DECISIONS.md)). Decide stage is still the stub rule (any blocker, including low confidence → ESCALATE; otherwise the agent's decision), so verdicts can now be APPROVE |
| 2 | Evidence graph | NetworkX graph of every audit (`core/graph`): two-level node/edge types, `supports`/`contradicts` only from auditor findings, claim lineage down to re-read raw bytes, evidence for/against; persisted to SQLite. Evidence layer: 4 format adapters with span provenance, SQLite store keeping raw content, Beta reliability priors per source type. Stance edges come from the evidence each verification rests on (quotes or the auditor's observations); omissions link to their observations; conflict edges follow the weighed sides, and policy results link to the evidence they rest on |
| 3 | Confidence mechanism | Decomposed and **uncalibrated** (`core/contracts/confidence.py`): claim support (LLM-only support at half credit), source reliability (noisy-OR over independent evidence bases, from the priors), optional agreement over re-runs of the agent (`@audited(samples=N)`, `POST /audit/sampled`), conflict, completeness and soft-rule flags, combined as a weighted product with per-domain weights and threshold in the policy pack. Every breakdown is labelled `uncalibrated`, and the trace recomputes every component and the overall. Tests move each component one at a time ([decision log](docs/PHASE5_DECISIONS.md)). Calibration against outcomes is not built yet |
| 4 | Audit trail | Every audit emits a validated `AuditTrace` (JSON Schema + Pydantic) via SDK and `POST /audit`; the trace recomputes policy evidence, forbidden-rule findings, conflict shares and resolutions, the missing-information ranking and the confidence breakdown, so none of them can be narrated; `GraphRepository` stores traces in SQLite and re-validates them on load (the API does not persist yet) |
| 5 | Outcome feedback | Contract defined (`Outcome`, `validate_feedback`); feedback loop not built |
| 6 | Error attribution | Contract defined (`ErrorAttribution` judging agent and auditor, party/node-kind rules); attribution logic not built |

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
print(result.decision, result.requires_human, [b.code for b in result.verdict.blockers])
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
print(trace.verdict.decision, [b.key for b in trace.verdict.blockers])
```

## Testing

```bash
uv run pytest                                   # every test (make test)
uv run pytest --cov --cov-report=term-missing   # with line+branch coverage (make coverage)
```

- Any warning counts as a test failure.
- CI runs lint and the full suite with coverage on Python 3.11 and 3.13 and fails below 95%.
- Every trace invariant has a test that breaks exactly that invariant.
- The committed JSON Schemas are checked against the models (drift test), and the
  examples are validated against both the models and the schemas.
- The committed eval report is regenerated by a test and must match exactly, so its
  numbers can't be edited by hand.

## Layout

```
core/conflicts/     conflicting evidence across sources, weighed by source reliability
core/contracts/     Pydantic v2 data contracts (domain-agnostic)
core/engine/        auditor pipeline: context, stages, in-memory evidence store
core/evidence/      adapter protocol, span checks, SQLite evidence store, source reliability
core/graph/         evidence graph: build, lineage and for/against queries, rendering, persistence
core/policy/        policy packs, rule evaluation, missing information and its ranking
core/storage/       the SQLite database (SQLAlchemy Core tables)
core/verification/  claim verification: packs, matchers, observations, verifier, omissions, LLM layer
plugins/            format adapters, policy packs, source priors and verification packs (YAML), LLM providers
sdk/                agent-side @audited decorator + transports; imports only core.contracts
api/                FastAPI service: POST /audit, POST /audit/sampled, GET /health
demos/              mock agent and end-to-end demo scripts (phase1_skeleton ... phase5_confidence)
evals/              labelled eval sets and runners (claim_verification)
simulator/          synthetic world with hidden ground truth (later)
frontend/           trace and evidence-graph viewer (later)
docs/               architecture, ADRs, JSON Schemas, examples
tests/              contracts, engine, evidence, verification, conflicts, policy, evals, graph, plugins, storage, sdk, api, demos, layout
```
