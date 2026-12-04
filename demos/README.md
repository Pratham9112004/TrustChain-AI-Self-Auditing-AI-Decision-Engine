# demos/

End-to-end demo scripts: an agent submits proposals, the auditor returns verdicts and
traces.

- `mock_agent.py`: a throwaway mock agent (fixed expense claim) and the evidence store
  it is audited against. One claim cites evidence that exists; one cites evidence that
  doesn't.
- `phase1_skeleton.py`: audits the mock agent through the SDK in-process and over REST
  and checks that both paths produce the same audit.

```bash
uv run python -m demos.phase1_skeleton
```
