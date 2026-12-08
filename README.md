# TrustChain

**An independent audit layer for AI agent decisions.** Your coding agent proposes a
decision or a risky action; TrustChain checks it against the evidence before it takes
effect, and you get the verdict together with the full audit.

[![CI](https://github.com/Pratham9112004/trustchain/actions/workflows/ci.yml/badge.svg)](https://github.com/Pratham9112004/trustchain/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![MCP server](https://img.shields.io/badge/MCP-server-purple)
![Claude Code plug-in](https://img.shields.io/badge/Claude%20Code-plug--in-orange)

AI agents make decisions that shape your project, such as a new dependency, a database
choice or a schema migration. They also run commands that are hard to undo: `rm -rf`,
`git push --force`, a secret written into a file. Usually all you see afterwards is
"done". TrustChain sits between the agent and the effect:

- The agent **submits** its important decisions (architecture, technical, project) and
  risky actions to an MCP server.
- An **independent auditor** re-reads every source the agent cites, applies
  deterministic policy rules, looks for conflicting evidence and missing information,
  and computes a verdict. The agent never grades itself. An optional LLM reviewer can
  make a verdict stricter but never approve anything.
- **You** get a readable audit record for every decision. A person, never the agent,
  approves or rejects anything that needs one.

It works with any MCP-capable agent (Claude Code, Cursor, VS Code Copilot, Claude
Desktop). In Claude Code it also installs as a plug-in whose hooks work without the
agent's cooperation: risky tool calls are gated before they run, and decisions the
agent made without submitting them are caught at the end of its turn.

| Verdict | What happens |
|---|---|
| `ALLOW` | approved automatically (the only verdict that is) |
| `ALLOW_WITH_WARNINGS` | a person approves or rejects, with the warnings in front of them |
| `ESCALATE_TO_HUMAN` | a person must decide |
| `BLOCK` | rejected; the agent gets concrete corrections to fix and resubmit |

## What an audit looks like

The agent claims the README says the service must run on a Kubernetes cluster.
TrustChain re-reads `README.md`, finds no such text and blocks the decision (output
trimmed):

```
TrustChain audit trc_d91f4d5c36b84b1e: Use SQLite for the ledger
BLOCK: blocked; fix the corrections and resubmit. Status blocked.

Findings:
- must_fix: Fix or drop the claims code proved false, then resubmit: claim clm_1q1
  (cited.quote = 'The service must run on a Kubernetes cluster.', citing
  ev_f16b99ad646652d0 (README.md line=3)) quotes text the source does not contain.
- should_fix: The audit's confidence (0.00) is below the threshold (0.50). ...

Full audit: .trustchain/audits/shared/trc_d91f4d5c36b84b1e.md
```

A risky command goes to a person instead:

```
TrustChain audit trc_18a0cf2f0a1d2d35: Run rm -rf build/
ESCALATE_TO_HUMAN: escalated; a person must decide. Status pending.
- should_fix: A person must approve this action first: A recursive or forced delete is
  approved by a person.
```

Every audit, whatever its verdict, is saved as a readable `.md` and a machine-readable
`.json` trace under `.trustchain/audits/` and listed in `INDEX.md`. A hash-chained log,
which `trustchain verify` checks, covers all of them. The trace follows the decision end
to end:

**evidence used → provenance → reasoning path → uncertainty → conflicting evidence → policy constraints → verdict → outcome**

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) on your PATH.
TrustChain runs on Python 3.11 or later, which uv downloads if you don't have it.

### Claude Code

In Claude Code:

```
/plugin marketplace add Pratham9112004/trustchain
/plugin install trustchain@trustchain
```

In the VS Code extension, `/plugin` is not available: type `/plugins` to open **Manage
plugins** and add the marketplace `Pratham9112004/trustchain` there, or run the same
commands in a terminal as `claude plugin marketplace add ...` and `claude plugin install
...`. Add `--scope project` to the install to enable TrustChain for the current project
only.

Start a new session: the first one sets up the plug-in's environment, which can take a
minute. The hooks run through `bash`; on Windows that is the Git Bash from Git for
Windows.

If `/mcp` shows the trustchain server as failed in that first session, it most likely
timed out while the environment was being set up: reconnect it from `/mcp` or start a
new conversation. Claude Code gives an MCP server 30 seconds to start; on a slow machine
TrustChain can need longer, so raise the limit in your Claude Code settings
(`.claude/settings.json` or `~/.claude/settings.json`):

```json
{ "env": { "MCP_TIMEOUT": "120000" } }
```

Then install the `trustchain` command, which you use to approve or reject what the
plug-in holds for you:

```bash
uv tool install git+https://github.com/Pratham9112004/trustchain
```

To try it, ask the agent to run `rm -rf build`: Claude Code's permission prompt shows
the TrustChain audit. The plug-in brings:

| Part | What it does |
|---|---|
| MCP server | the tools below, on the project Claude Code is working in |
| skill `trustchain` | tells the agent which decisions to submit, how to cite evidence, and never to answer for the user |
| PreToolUse hook | checks every Bash, PowerShell, Write, Edit, MultiEdit and NotebookEdit call against the project's action rules. A call no rule matches passes untouched (no record). A matched call is audited: **BLOCK** denies it, with the corrections for the agent; a call that needs a person is put to the user in Claude Code's permission prompt, with the audit in it. Where no prompt is certain (`bypassPermissions`, `dontAsk`, or a file edit under `acceptEdits`) the call is denied and held: after `trustchain approve <id>`, the identical call is let through once. If the hook cannot check a call, the call is blocked. |
| PostToolUse hooks | record each tool call in the hash-chained log: shell and web output in full (up to 100,000 characters), file reads and writes by hash only. A gated call that ran is recorded on its audit; when the user was asked, the call running is recorded as their approval (marked as inferred). |
| Stop hook | a prompted call that never ran is recorded as rejected. Edits to dependency manifests, CI, container and infrastructure files and migrations, and `npm install x`-style commands, that no submitted decision names become a *detected* decision, escalated to a person; the agent is asked once to submit it properly. With an LLM configured, the model may name further undeclared decisions from the agent's final message; each must cite a real change or quote the message. |

For plug-in development, use `claude --plugin-dir /path/to/a/clone`.

### Other agents (MCP)

Clone the repository and install it:

```bash
git clone https://github.com/Pratham9112004/trustchain
cd trustchain
uv sync
```

`uv sync` installs two commands (run them with `uv run` or from the activated venv):
`trustchain-mcp`, the MCP server over stdio, and `trustchain`, the CLI. Register the
server with your agent, for example in a project's `.mcp.json` (Claude Code) or the
client's MCP settings:

```json
{
  "mcpServers": {
    "trustchain": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/trustchain", "trustchain-mcp", "--project", "."]
    }
  }
}
```

The same server works in other clients. Cursor (`.cursor/mcp.json`) and Claude Desktop
(`claude_desktop_config.json`) use the `mcpServers` shape above; give `--project` an
absolute path there, since Claude Desktop has no project directory. VS Code
(`.vscode/mcp.json`):

```json
{
  "servers": {
    "trustchain": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--project", "/path/to/trustchain", "trustchain-mcp",
               "--project", "${workspaceFolder}"]
    }
  }
}
```

The hooks are Claude Code's; in other clients the agent submits decisions itself and the
risky-action rules apply to the actions it submits.

## MCP tools

The project directory is `--project`, else `TRUSTCHAIN_PROJECT`, else
`CLAUDE_PROJECT_DIR`, else the working directory. The server creates `.trustchain/` there
on first use. Its tools:

| Tool | What it does |
|---|---|
| `submit_decision` | audit a decision or risky action; returns the verdict, whether the agent may proceed, the readable audit, corrections and the record path. When the audit needs a person and the client supports form elicitation, the client asks the person before the tool returns. |
| `decision_status` | the current status of an audit: approved, pending, rejected, blocked or superseded |
| `get_audit` | the readable audit record |
| `list_audits` | recent audits, optionally by status |
| `report_outcome` | what actually happened after the decision, recorded on the audit (not learned from: only a person's report is) |
| `mark_confidential` | move an audit's record to the private folder (the agent can never make one less private) |

A submission names its `kind` (`architecture`, `technical`, `project` or
`risky_action`), the decision, the rationale, the alternatives and risks considered,
reversibility, impact, and its claims. Each claim may cite a file and a verbatim quote
(re-read by the auditor), a web page, a command's output or something the user said
(recorded as self-reported), or state a structured field such as `python.requires`,
which the auditor reads from the project's own config. A command citation without pasted output uses the
output the Claude Code hook captured when the command ran (within 24 hours). A
`risky_action` carries the tool call (`tool`, `command`, `paths`, `content`). To fix a
held or blocked decision the agent resubmits with `revises` set to the old audit id.

## Approving, rejecting and reporting outcomes

Run these in a terminal, in the project folder:

```bash
trustchain pending                      # audits waiting for a person
trustchain audits show trc_1a2b3c4d       # the readable record (the full id or a unique prefix of 8+ chars)
trustchain approve trc_1a2b3c4d           # needs a terminal; type the id's last 6 chars to confirm
trustchain reject  trc_1a2b3c4d
trustchain audits list [--status pending]
trustchain audits share|unshare trc_1a2b3c4d
trustchain outcome trc_1a2b3c4d reverted --note "too slow" --fact python.requires=">=3.12"
                                        # held_up | reverted | failed | overruled | other
trustchain verify                       # check the hash-chained log of this project
trustchain attribute --all --save --report   # error attribution over the project's judged audits
```

`trustchain outcome` asks for the same confirmation as `approve`, so the agent cannot
report for the person; the risky-action rules also stop the agent running any of these
commands.

Every audit, whatever its verdict, gets `.trustchain/audits/<shared|private>/<id>.md`
and `<id>.json`, listed in that folder's `INDEX.md`. `.trustchain/.gitignore` keeps the
database and the private folder out of git; TrustChain never commits anything itself.

## Configure a project

`.trustchain/policy.yaml` is optional and starts as a commented template:

```yaml
requirements: [README.md, docs/requirements*]   # files swept into every audit
confidential:
  paths: ["finance/*"]        # audits citing or touching these stay private
  keywords: [acquisition]     # ...or mentioning these words
llm: {provider: anthropic, model: claude-sonnet-5-5, verify: true, review: true}
hooks:
  detect_undeclared: true     # the Stop hook's detector (Claude Code)
  decision_files: {ci: [".github/workflows/*", "ci/*"]}   # replaces that category's globs
packs:
  architecture:
    disable: [rule_architecture.risks_named]
    override:
      rule_architecture.high_impact_needs_a_person: {on_fail: flag, severity: soft}
```

Packs are `architecture`, `technical`, `project` and `risky_action`; `add` appends
rules and `confidence` changes the weights. Hard rules change only by editing this file.
Without an `llm` section (or without `ANTHROPIC_API_KEY`) the auditor runs with the
offline `MockLLM`: free-text claims stay UNSUPPORTED and there is no reviewer.

## How it works

- **Independent checks come first.** Policy rules, structured evidence matching,
  conflict detection and required information are checked by code. The auditor re-reads
  cited sources itself; text the agent supplies is never treated as verified on its own.
- **The audit trail is a by-product.** Verdict, confidence and trace are computed from
  stored artifacts, not written afterwards as a story.
- **Hard rules are final.** No LLM and no agent can override them; only editing
  `.trustchain/policy.yaml` changes one.
- **Replayable.** The same inputs and component versions give the same audit
  (`trustchain replay`); LLM answers are cached.
- **Confidence is honest.** It is a decomposed heuristic labelled *uncalibrated* until
  your outcome reports allow calibrating it.
- **Confidential by default when unsure.** Records go to `audits/shared/` (may be
  committed) or `audits/private/` (always gitignored). The agent can make a record more
  private, never less.

The full design is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), and each decision
behind it is a short ADR in [docs/DECISIONS.md](docs/DECISIONS.md).

## Known limits

- **It is not a sandbox.** Action rules match commands and paths by pattern, so a
  reworded command can slip past them. Use TrustChain alongside your agent's own
  permission settings, not instead of them.
- On 47 hand-labelled decisions and actions it gets 39 right (83%), with 9/9 BLOCK
  precision and 9/11 BLOCK recall. The 5 cases it wrongly auto-approves are all known
  limits, such as a deny-list evaded by rewording or a self-declared "reversible"; see
  [the report](evals/decision_audit/REPORT.md).
- Without an LLM configured, free-text claims stay UNSUPPORTED and there is no reviewer.
- Confidence is uncalibrated until enough outcomes have been reported.
- The hooks exist only in Claude Code. In other clients the agent has to submit its
  decisions itself.
- The hooks are tested with the JSON Claude Code sends, not inside a running session;
  [this checklist](docs/ARCHITECTURE.md#checking-the-plug-in-live) checks them live.

## Deliverables

TrustChain was built for a hackathon's AI track. The six required deliverables, and
where each one lives:

| # | Deliverable | Status |
|---|-------------|--------|
| 1 | Decision engine (ALLOW / ALLOW_WITH_WARNINGS / ESCALATE_TO_HUMAN / BLOCK) | ✅ A pipeline of ten stages, eleven with the reviewer (`core/engine`). Claim verification (`core/verification`): every claim SUPPORTED / CONTRADICTED / UNSUPPORTED with a coded reason, layer and method; quotes the agent cites are re-read from the file by code, and self-reported sources (web pages, pasted command output, user statements) never support a claim alone; command output the Claude Code hook captured is independent evidence, unless the command could print text the agent wrote into it (`echo`, heredocs, inline code). Policy packs with seven generic rule kinds, including `action` rules that match the tool call itself (`rm -rf`, force-push, secrets in writes) and `claim_integrity` rules that block a claim code proves false. A built-in decision pack (`plugins/decision_pack`) with per-project overrides. An optional, severity-tiered LLM reviewer that can escalate but never approve or clear a blocker. Corrections for held and blocked decisions computed from findings (`core/corrections`). Measured on 47 hand-labelled decisions (`make eval-decisions`) and 65 labelled claims (`make eval`). |
| 2 | Evidence graph | ✅ NetworkX graph of every audit (`core/graph`): `supports` / `contradicts` only from auditor findings, never from agent citations; claim lineage down to the re-read raw bytes; evidence for and against; persisted to SQLite. Four format adapters with span provenance (`plugins/adapters`). |
| 3 | Confidence mechanism | ✅ Decomposed and labelled **uncalibrated** (`core/contracts/confidence.py`): claim support, source reliability, optional agreement over re-runs, conflict, completeness, soft-rule flags, as a weighted product the trace recomputes. Calibrated from outcomes on a rolling window (Platt, then isotonic, shrunk to the base rate), attached as advisory. |
| 4 | Audit trail | ✅ A validated `AuditTrace` (JSON Schema + Pydantic) assembled only from per-stage stored artifacts; a cited plain-language summary; a readable `.md` record and its `.json` trace for **every** audit, listed in `INDEX.md` and updated by human answers, revisions, outcomes and what became of a gated tool call; audits the hooks made (an intercepted tool call, a decision detected afterwards) are marked by origin; shared or private by confidentiality rules (private when unsure); an append-only, hash-chained audit log over traces and events (`trustchain verify`); replay with version checks and cached LLM answers (`trustchain replay`). |
| 5 | Outcome feedback | ✅ Outcomes read by outcome adapters and linked to their audit, predicted next to actual; revealed facts checked against the auditor's observations; source reliability as a Beta posterior with forgetting; a self-recomputing learning ledger. A seeded run shows a degrading source caught and calibration error falling (`tests/feedback/test_longitudinal.py`). In a project, a person's report (`trustchain outcome`: held up, reverted, failed, overruled) on a decision that went ahead is learned from: revealed facts check the sources the audit read, the learned reliability is used by later audits, and each record shows its calibration status. The agent's own `report_outcome` is recorded but never learned from (no agent grades itself). |
| 6 | Error attribution | ✅ Every judged audit with regret is attributed to the brief's seven causes by counterfactual replays and exact Shapley shares (`core/attribution`), in truth or production mode, aggregated by cause, source and agent with recommendations that are never applied automatically (`trustchain attribute`, on a project's audits by default). Planted-cause probes recover their cause (`tests/attribution/test_planted_run.py`). |

## Development

Requires [uv](https://docs.astral.sh/uv/). On Windows `make` is usually missing, so run
the `uv run` lines from the Makefile directly.

```bash
uv sync                                               # make install
uv run pytest                                         # make test
uv run ruff check . && uv run ruff format --check .   # make lint
uv run python -m core.contracts.export_schema         # make schema
```

### The core as a library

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

Operator commands over an audit database (`--project DIR` instead of `--db` works on a
project's `.trustchain/`, and is the default for `attribute`, which then uses the
decision pack's attribution settings):

```bash
trustchain verify --db audit.db                 # add --expect-head sha256:... to catch truncation
trustchain replay --db audit.db --all --plugins DIR
trustchain attribute --db audit.db --all --save --report --plugins DIR
```

The decision eval (47 hand-labelled decisions and actions run through the real decision
pack; the report is committed and a test checks it is current):

```bash
make eval-decisions   # or: uv run python -m evals.decision_audit --report evals/decision_audit/REPORT.md
```

It reports 39/47 correct (83%), 9/9 BLOCK precision and 9/11 BLOCK recall. The 5 cases
it auto-approves wrongly are all labelled known limits (e.g. a deny-list evaded by
rewording, a self-declared "reversible"); see [the report](evals/decision_audit/REPORT.md).

The claim-verification eval (65 labelled claims in the test kit's two decision kinds):

```bash
make eval    # or: uv run python -m evals.claim_verification --cases tests/kit/eval_cases --packs tests/kit/plugins/verification_packs --report eval-report.md
```

To use a real model for free-text claims instead of the abstaining `MockLLM`, install
the optional extra (`uv sync --extra llm`), sign in (`ANTHROPIC_API_KEY`), and pass
`LLMEntailmentVerifier(CachedLLM(AnthropicProvider(), cache))` as `free_text=` to
`default_pipeline`, or run the eval with `--free-text anthropic`.

### Testing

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
- The built-in decision pack is tested through the real product layer: the MCP server
  in memory and over stdio (a client process talking to `trustchain-mcp`, elicitation
  included), the CLI's approval commands, and the decision eval report, which a test
  regenerates and compares with the committed one.
- The Claude Code hooks are driven with the JSON Claude Code sends, through every
  permission mode, the ask / hold / allow-once / block paths, captures, prompt expiry,
  undeclared-decision detection (with a scripted LLM), and as real processes
  (`trustchain-hook`, `hooks/run.sh`). The plug-in manifests are checked against the
  code, and three processes append to one project database at once to check the
  hash chain survives.
- The hooks are not tested inside a running Claude Code session here; see the live
  checklist in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#checking-the-plug-in-live).

### Layout

```
core/       the auditor: contracts, pipeline, evidence, verification, conflicts, policy, confidence,
            summary, graph, audit log, replay, storage, outcome feedback, error attribution
plugins/    format adapters, the Anthropic LLM provider, generic outcome adapters
plugins/decision_pack/  the built-in decision pack: policy, verification and source-prior YAML
trustchain/ the product layer: submissions, evidence collection, confidentiality, records,
            the per-project service and the MCP server
trustchain/claude_code/  the Claude Code hooks: the gate, captures, the undeclared-decision detector
.claude-plugin/, hooks/, skills/  the Claude Code plug-in: manifest, marketplace, hook config, skill
cli/        trustchain verify / replay / attribute / pending / approve / reject / outcome / audits
evals/      the decision eval (cases + report) and the claim-verification eval harness
docs/       architecture, ADRs, JSON Schemas, examples
tests/      tests per package, scenarios, and the synthetic test kit (tests/kit/)
```

## Status

Version 0.1.0, an early release. Bug reports and ideas are welcome in
[issues](https://github.com/Pratham9112004/trustchain/issues).

## License

[MIT](LICENSE)
