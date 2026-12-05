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

```bash
uv run python -m demos.phase1_skeleton
uv run python -m demos.phase2_evidence
uv run python -m demos.phase3_verification
```
