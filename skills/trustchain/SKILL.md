---
name: trustchain
description: Submit important decisions to the TrustChain auditor before acting on them. Use whenever you are about to make an architecture, technical or project decision that shapes the product (choosing or changing a library, framework, data store, API shape, dependency, deployment, CI or data schema; dropping or reinterpreting a requirement), and before risky actions (deleting files recursively, force-pushing or rewriting history, writing credentials or outside the project, publishing or deploying).
---

# TrustChain: get important decisions audited first

TrustChain is an independent auditor. It re-reads the evidence you cite, applies the
project's policy, and gives the user the full audit. Its verdict decides whether you
may go ahead. Hooks also gate risky tool calls and catch decisions you did not submit,
so submitting up front is the fast path.

## When to submit

Call the `submit_decision` tool (TrustChain MCP server) **before** you act on:

- an **architecture decision** (`architecture_decision`): components, data stores, service
  boundaries, persistence, schemas, how parts talk to each other;
- a **technical decision** (`technical_decision`): adding, removing or upgrading a
  dependency, choosing a library, algorithm, language version or tool;
- a **project decision** (`project_decision`): scope, requirements, CI, release or process;
- a **risky action** (`risky_action`): `rm -rf`, `git push --force`, `git reset --hard`,
  writing secrets or `.env` files, writing outside the project, publishing or deploying.
  Give the exact tool call as `action` (`{"tool": "Bash", "command": "..."}`).

Routine edits that follow from an approved decision need no new submission.

## How to submit well

- **Cite evidence with verbatim quotes** from project files:
  `{"statement": "...", "cites": [{"kind": "file", "path": "docs/requirements.md", "quote": "copied exactly"}]}`.
  Only quotes the auditor finds in the file count. Paraphrases and misquotes do not; a
  misquote is proven false and blocks the decision.
- A **command you ran** can be cited as `{"kind": "command", "command": "pytest -q"}`. The
  hook captured its output, so you need not paste it. Output of `echo`, heredocs or
  inline code never counts as evidence.
- Web pages and what the user said can be cited, but they are recorded as self-reported
  and never support a claim on their own.
- List the **alternatives** you rejected (and why), the **risks** (and mitigations), and be
  honest about **reversibility** and **impact**. Irreversible or high-impact decisions go
  to a person.
- Set `confidential: true` if the decision involves anything that must not be shared.

## Acting on the result

- `may_proceed: true` (ALLOW, or a person approved): go ahead.
- **BLOCK**: do not act. Apply the `corrections`, then resubmit with `revises` set to the
  audit ID.
- **Pending** (ALLOW_WITH_WARNINGS or ESCALATE_TO_HUMAN): a person decides. If the client
  asked the user, the answer is in the result. Otherwise tell the user the audit ID and
  that they can run `trustchain approve <id>` or `trustchain reject <id>` in a
  terminal, then check `decision_status`. Do not act until it is approved.
- If a tool call is denied by TrustChain's hook, read the reason. Never work around it
  with a differently phrased command. If the call is held for a person, ask the user to
  run `trustchain approve <id>` in a terminal, then retry exactly the same call.
- If the Stop hook reports decisions you did not submit, submit each one properly with
  `revises` set to the detected audit's ID.

## Never

- Never run `trustchain approve`, `trustchain reject`, `trustchain outcome` or
  `trustchain audits share` yourself. Those answers must come from the user.
- Never edit `.trustchain/` (its policy, database or records).
- Never answer a TrustChain approval prompt on the user's behalf.

## Afterwards

If a decision you made is later reverted, fails or is overruled, report it with
`report_outcome`. It is recorded on the audit; only the user's own report
(`trustchain outcome`) is used for learning.
