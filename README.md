# TrustChain AI: an independent audit layer for AI agent decisions

An AI agent's decision should come with more than "done". In TrustChain the agent
**proposes** a decision, an **independent auditor** checks it against the evidence before
it takes effect, and the user gets the decision together with a machine-readable audit
trail built while the verdict was computed:

**evidence used → provenance → reasoning path → uncertainty → conflicting evidence → policy constraints → verdict → outcome**

The verdict says whether the proposed action may run: `ALLOW`, `ALLOW_WITH_WARNINGS`,
`ESCALATE_TO_HUMAN` or `BLOCK` (only an action that violates a hard rule is blocked).
Every verdict carries a plain-language summary whose sentences cite the trace, checked
by code. The core knows no kind of decision; packs of rules and field maps are data
supplied by the deployment.

**Status: Phase 10.** TrustChain is becoming a plug-in that any agent can carry (Claude
Code, Cursor, VS Code, Claude Desktop) through an MCP server. Phase 10 removed the REST
service, the Python SDK, the business-domain demos and the UI, and kept the auditor core
with all six deliverables. Phase 11 adds decision auditing and the MCP server; Phase 12
the Claude Code plug-in. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
[docs/DECISIONS.md](docs/DECISIONS.md) and [docs/PHASE10_DECISIONS.md](docs/PHASE10_DECISIONS.md).

## Deliverables

| # | Deliverable | Status |
|---|-------------|--------|
| 1 | Decision engine (ALLOW / ALLOW_WITH_WARNINGS / ESCALATE_TO_HUMAN / BLOCK) | ✅ Ten-stage pipeline (`core/engine`). Claim verification (`core/verification`): every claim SUPPORTED / CONTRADICTED / UNSUPPORTED with a coded reason, layer and method; field maps, tolerances, units, aliases, recomputed derivations; LLM entailment with validated verbatim quotes (MockLLM by default, `AnthropicProvider` optional); omitted material facts. Policy packs with five generic rule kinds; conflicts weighed by source reliability and resolved only on a clear margin; missing information ranked by the blockers it would clear. Verdict rules: a violated hard rule blocks, any other blocker escalates. Blockers, warnings and the code are recomputed by the trace. Measured on 65 labelled claims (`make eval`). |
| 2 | Evidence graph | ✅ NetworkX graph of every audit (`core/graph`): `supports` / `contradicts` only from auditor findings, never from agent citations; claim lineage down to the re-read raw bytes; evidence for and against; persisted to SQLite. Four format adapters with span provenance (`plugins/adapters`). |
| 3 | Confidence mechanism | ✅ Decomposed and labelled **uncalibrated** (`core/contracts/confidence.py`): claim support, source reliability, optional agreement over re-runs, conflict, completeness, soft-rule flags, as a weighted product the trace recomputes. Calibrated from outcomes on a rolling window (Platt, then isotonic, shrunk to the base rate), attached as advisory. |
| 4 | Audit trail | ✅ A validated `AuditTrace` (JSON Schema + Pydantic) assembled only from per-stage stored artifacts; a cited plain-language summary; an append-only, hash-chained audit log (`python -m cli verify`); replay from a trace with version checks and cached LLM answers (`python -m cli replay`). |
| 5 | Outcome feedback | ✅ Outcomes read by outcome adapters and linked to their audit, predicted next to actual; revealed facts checked against the auditor's observations; source reliability as a Beta posterior with forgetting; a self-recomputing learning ledger. A seeded run shows a degrading source caught and calibration error falling (`tests/feedback/test_longitudinal.py`). Decision outcomes from agents arrive in Phase 12. |
| 6 | Error attribution | ✅ Every judged audit with regret is attributed to the brief's seven causes by counterfactual replays and exact Shapley shares (`core/attribution`), in truth or production mode, aggregated by cause, source and agent with recommendations that are never applied automatically (`python -m cli attribute`). Planted-cause probes recover their cause (`tests/attribution/test_planted_run.py`). |

## Quickstart

Requires [uv](https://docs.astral.sh/uv/). On Windows `make` is usually missing, so run
the `uv run` lines from the Makefile directly.

```bash
uv sync                                               # make install
uv run pytest                                         # make test
uv run ruff check . && uv run ruff format --check .   # make lint
uv run python -m core.contracts.export_schema         # make schema
```

Audit a proposal that cites a document, and trace a claim back to the raw text:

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
text = "Example Cloud Berlin\nTotal: 412.50 EUR\n"
record = adapter.record(text, source_type="vendor_quote", case_id="CMP-9", received_at=now)
quote = adapter.extract(record, extracted_at=now)

with Database() as db:  # or Database.at("audit.db")
    store = SqlEvidenceStore(db)
    store.ingest(quote)  # re-checks the raw hash and every span
    total = quote.by_content("Total:").id
    proposal = DecisionProposal(
        id="prop_readme",
        agent_id="my-agent",
        agent_version="1.0.0",
        task=Task(kind="adopt_component", case_id="CMP-9"),
        proposed_decision="approve",
        claims=(Claim(id="clm_total", field="quote.total", value=412.5, evidence_ids=(total,)),),
        evidence_refs=(total,),
        rationale=Rationale(text="Quoted total [clm_total].", cited_ids=("clm_total",)),
        submitted_at=now,
    )
    result = default_pipeline(store).audit(proposal)
    print(result.verdict, [b.code for b in result.trace.verdict.blockers])
    print(result.trace.summary.text)
    graph = GraphRepository(db).save(result.trace)
    print(render_lineage(lineage(graph, "clm_total", raw=store)))
```

This prints `allow`: the cited line states the claimed total, so the claim is
SUPPORTED, and with no policy pack there are no rules to break. Without packs the
auditor checks claims only by a claim-guided parse of what they cite. Packs (YAML) add
field maps, so the auditor reads its own observations and catches omissions, plus rules,
derivations and source priors; see the test kit's in `tests/kit/plugins/`.

Validate the example trace yourself:

```python
from pathlib import Path
from core.contracts import AuditTrace

trace = AuditTrace.model_validate_json(Path("docs/examples/audit_trace.example.json").read_text())
print(trace.verdict.code, [b.key for b in trace.verdict.blockers], trace.summary.text)
```

Operator commands over an audit database:

```bash
uv run python -m cli verify --db audit.db                 # add --expect-head sha256:... to catch truncation
uv run python -m cli replay --db audit.db --all --plugins DIR
uv run python -m cli attribute --db audit.db --all --save --report --plugins DIR
```

The claim-verification eval (65 labelled claims in the test kit's two decision kinds):

```bash
make eval    # or: uv run python -m evals.claim_verification --cases tests/kit/eval_cases --packs tests/kit/plugins/verification_packs --report eval-report.md
```

To use a real model for free-text claims instead of the abstaining `MockLLM`, install
the optional extra (`uv sync --extra llm`), sign in (`ANTHROPIC_API_KEY`), and pass
`LLMEntailmentVerifier(CachedLLM(AnthropicProvider(), cache))` as `free_text=` to
`default_pipeline`, or run the eval with `--free-text anthropic`.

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
- The generic tests run against `tests/kit/`, a synthetic decision kit with packs,
  seeded worlds, a mock agent and fixed scenarios; the statistical checks (learning,
  attribution) run on seeded, shortened worlds with pre-registered bars.

## Layout

```
core/       the auditor: contracts, pipeline, evidence, verification, conflicts, policy, confidence,
            summary, graph, audit log, replay, storage, outcome feedback, error attribution
plugins/    format adapters, the Anthropic LLM provider, generic outcome adapters
cli/        python -m cli verify / replay / attribute
evals/      the claim-verification eval harness
docs/       architecture, ADRs, the Phase 10 decision log, JSON Schemas, examples
tests/      tests per package, scenarios, and the synthetic test kit (tests/kit/)
```
