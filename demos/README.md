# demos/

End-to-end demo scripts: an agent submits proposals, the auditor returns verdicts and
traces.

- `mock_agent.py`: a throwaway mock agent (fixed expense claim) and the evidence store
  it is audited against. One claim cites evidence that exists; one cites evidence that
  doesn't.
- `phase1_skeleton.py`: audits the mock agent through the SDK in-process and over REST
  and checks that both paths produce the same audit.
- `phase2_evidence.py`: raw records through the four adapters into a SQLite store, then
  the audit's evidence graph and each claim's lineage down to the raw bytes.
- `phase3_verification.py`: one expense proposal with a claim planted for every path
  through the verifier (field map, claim-guided parse, derivation, LLM with a valid and a
  fake quote) and an omitted material fact; exits non-zero if any claim gets another
  status than planted.
- `phase4_policy.py`: two loan applications against the loan policy pack: a conflicting
  file (a resolved debt conflict that carries into the DTI, an unresolved employer
  conflict, a human-approval rule, a forbidden hard pull) and a thin file with a ranked
  missing-information report; exits non-zero if any finding differs from the planted one.
- `phase5_confidence.py`: a clean loan file approved with its full confidence breakdown,
  then one change at a time (an unsupported claim, no priors, an unstable agent, the two
  Phase 4 files) with a table of which component each lowers; exits non-zero unless each
  change lowers its own component and the overall score.
- `phase6_verdict.py`: five loan proposals, one per verdict path, with every stage
  artifact stored, a hash-chained audit log and a replay of each trace.
- `phase7_learning.py`: a longitudinal loan run against a simulated world with hidden
  truth: outcomes update source reliability and calibration (`--report` writes the
  generated report and plots).
- `loan_agents.py`, `phase8_attribution.py`: loan agents that read only their evidence
  (so attribution can re-run them) and the planted-cause attribution run.
- `phase9_domains.py`, `phase9/`: three more agents in three domains (refund approval,
  code-change review, support answers from retrieved documents), each with its own
  simulated world, delayed outcomes and a canary agent version, audited by **one**
  pipeline built from the shipped plugins. Prints per-domain results and exits non-zero
  if a pre-registered check fails; `--report docs/reports` also writes the report and a
  CSV of every case (built by `phase9_report.py`, which also makes the plugin table).

```bash
uv run python -m demos.phase1_skeleton
uv run python -m demos.phase2_evidence
uv run python -m demos.phase3_verification
uv run python -m demos.phase4_policy
uv run python -m demos.phase5_confidence
uv run python -m demos.phase6_verdict
uv run python -m demos.phase7_learning
uv run python -m demos.phase8_attribution
uv run python -m demos.phase9_domains                         # about 9 minutes
uv run python -m demos.phase9_domains --cases 60 --no-attribution   # quick look
```
