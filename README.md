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
| 1 | Decision engine (APPROVE / DENY / ESCALATE_TO_HUMAN) | Contracts defined (`DecisionProposal`, `Verdict` with gate rules and recomputed blockers); engine not built |
| 2 | Evidence graph | Node/edge model and integrity checks defined (`AuditTrace.references()`); NetworkX graph not built |
| 3 | Confidence mechanism | Contract defined (`ConfidenceBreakdown`, LOW_CONFIDENCE blocker); scoring not built |
| 4 | Audit trail | `AuditTrace` contract, JSON Schema and a validated hand-written example; no persistence yet |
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
plugins/            policy packs and adapters (later)
sdk/                agent-side client; may import only core.contracts (later)
api/                FastAPI service (later)
demos/              end-to-end demo scripts (later)
simulator/          synthetic world with hidden ground truth (later)
frontend/           trace and evidence-graph viewer (later)
docs/               architecture, ADRs, JSON Schemas, examples
tests/              contract tests, schema drift, layout and dependency rules
```
