"""The policy engine: packs of declarative rules, their evaluation, and missing information.

- ``pack``: policy packs (YAML) and the registry that selects one per task kind;
- ``evaluate``: each rule -> PASS / FAIL / NOT_EVALUABLE, with the claims, evidence and
  subjects it rests on (ADR-025);
- ``missing``: what the decision needs but the audit could not establish, ranked by how
  much each single item would change the verdict (ADR-027).

Pure logic: nothing here imports the engine.
"""
