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
[docs/DECISIONS.md](docs/DECISIONS.md).

## Deliverables

| # | Deliverable | Status |
|---|-------------|--------|
| 1 | Decision engine (APPROVE / DENY / ESCALATE_TO_HUMAN) | Staged pipeline runs end to end (`core/engine`); decide stage is a stub (any blocker → ESCALATE); blockers come from the shared `compute_blockers()` |
| 2 | Evidence graph | Node/edge model and integrity checks (`AuditTrace.references()`); case-scoped reference resolution is real; NetworkX graph not built |
| 3 | Confidence mechanism | Contract defined; stub stage reports 0.0 (`not_computed`), so nothing is approved yet; scoring not built |
| 4 | Audit trail | Every audit emits a validated `AuditTrace` (JSON Schema + Pydantic) via SDK and `POST /audit`; no persistence yet |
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

## Layout

```
core/contracts/     Pydantic v2 data contracts (domain-agnostic)
core/engine/        auditor pipeline: context, stages, evidence store
plugins/            policy packs and adapters (later)
sdk/                agent-side @audited decorator + transports; imports only core.contracts
api/                FastAPI service: POST /audit, GET /health
demos/              mock agent and end-to-end demo scripts
simulator/          synthetic world with hidden ground truth (later)
frontend/           trace and evidence-graph viewer (later)
docs/               architecture, ADRs, JSON Schemas, examples
tests/              contracts, engine, sdk, api, acceptance, layout and dependency rules
```
