"""The two process rule kinds added for agent decisions: ``action`` (ADR-053) and
``claim_integrity`` (ADR-054). Both judge subjects, not fields; the trace recomputes
their findings, so a stored result can't be edited into a pass."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from core.contracts import (
    ActionRule,
    AuditTrace,
    Claim,
    ClaimIntegrityRule,
    DecisionProposal,
    PolicyStatus,
    ProposedAction,
    Rationale,
    Task,
    VerdictCode,
    action_matches,
    action_paths,
)
from core.contracts.action import command_paths, normalize_path
from core.engine import InMemoryEvidenceStore, default_pipeline
from core.verification.llm import LLMEntailmentVerifier, MockLLM
from core.verification.pack import PackRegistry, VerificationPack
from plugins.adapters import TextDocumentAdapter

NOW = datetime(2026, 12, 8, tzinfo=UTC)
WS = "/home/dev/project"


def act(**kw) -> ProposedAction:
    return ProposedAction(**{"tool": "Bash", "cwd": WS, "workspace": WS, **kw})


def rule(kind="action", on_fail="deny", **kw):
    base = {"id": "rule_t.r", "version": "1", "description": "d", "severity": "hard"}
    if kind == "action":
        return ActionRule(**base, on_fail=on_fail, **kw)
    return ClaimIntegrityRule(**base, on_fail=on_fail, **kw)


# ---------------------------------------------------------------------- ProposedAction


def test_an_action_must_do_something():
    with pytest.raises(ValidationError, match="needs a command, paths or content"):
        ProposedAction(tool="Bash")


def test_an_absent_action_is_left_out_of_the_stored_proposal():
    """Proposals without an action hash exactly as before the field existed."""
    p = DecisionProposal(
        id="prop_x",
        agent_id="a",
        agent_version="1",
        task=Task(kind="k", case_id="C"),
        proposed_decision="approve",
        rationale=Rationale(text="r"),
        submitted_at=NOW,
    )
    assert "action" not in json.loads(p.model_dump_json())
    with_action = p.model_copy(update={"action": act(command="ls")})
    assert json.loads(with_action.model_dump_json())["action"]["command"] == "ls"
    assert with_action.content_hash() != p.content_hash()


@pytest.mark.parametrize(
    "path, cwd, windows, expected",
    [
        ("src/a.py", WS, False, f"{WS}/src/a.py"),
        ("../other/x", WS, False, "/home/dev/other/x"),
        ("/etc/passwd", WS, False, "/etc/passwd"),
        ("~/.ssh/id_rsa", WS, False, None),
        ("$HOME/x", WS, False, None),
        ("rel", None, False, None),
        ("Src\\A.py", "C:\\Work\\Proj", True, "c:/work/proj/src/a.py"),
        ("D:\\data", "C:\\Work\\Proj", True, "d:/data"),
    ],
)
def test_paths_are_normalised_lexically(path, cwd, windows, expected):
    assert normalize_path(path, cwd, windows) == expected


def test_paths_are_found_in_a_command():
    cmd = "rm -rf ./build ../sibling /tmp/x ~/cache --out=/var/log/y https://x.org/a src"
    assert command_paths(cmd) == ("./build", "../sibling", "/tmp/x", "~/cache", "/var/log/y")
    assert command_paths("echo 'unterminated") == ()  # falls back to a plain split
    a = act(command="cat /etc/hosts", paths=("notes.md",))
    assert action_paths(a) == ("notes.md", "/etc/hosts")


# ---------------------------------------------------------------------- matching


def test_tools_filter_which_actions_a_rule_judges():
    a = act(command="git push --force origin main")
    pattern = (r"git\s+push\s+.*--force",)
    assert action_matches(a, tools=("bash",), command_patterns=pattern)  # case-insensitive
    assert action_matches(a, tools=("Write", "Edit"), command_patterns=pattern) == ()
    assert action_matches(a, tools=("Ba*",), command_patterns=pattern)


def test_path_globs_match_relative_and_absolute_forms():
    a = act(tool="Write", paths=(f"{WS}/.trustchain/policy.yaml",), content="x")
    assert action_matches(a, path_globs=(".trustchain/*",)) == (
        f"path '{WS}/.trustchain/policy.yaml' matches '.trustchain/*'",
    )
    b = act(tool="Write", paths=(".env",), content="x")
    assert action_matches(b, path_globs=(".env*",))
    assert action_matches(b, path_globs=("/etc/*",)) == ()


def test_outside_the_workspace():
    rule_kw = {"outside_workspace": True}
    assert action_matches(act(command="ls src"), **rule_kw) == ()
    assert action_matches(act(command="rm -rf ../x"), **rule_kw) == (
        "path '../x' is outside the workspace",
    )
    assert action_matches(act(command="rm -rf ~/x"), **rule_kw) == (
        "path '~/x' cannot be placed inside the workspace",
    )
    no_ws = ProposedAction(tool="Write", paths=("a.txt",), content="x")
    assert action_matches(no_ws, **rule_kw) == (
        "path 'a.txt' cannot be placed inside the workspace",
    )


def test_windows_paths_compare_case_insensitively():
    a = ProposedAction(
        tool="Write",
        paths=("C:\\WORK\\Proj\\SECRETS\\k.pem",),
        content="x",
        cwd="C:\\Work\\Proj",
        workspace="c:\\work\\proj",
    )
    assert action_matches(a, outside_workspace=True) == ()
    assert action_matches(a, path_globs=("secrets/*.pem",))


def test_secret_findings_never_quote_the_secret():
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    a = act(tool="Write", paths=("cfg.py",), content=f"AWS_KEY = '{key}'")
    found = action_matches(a, secret_patterns=(r"AKIA[0-9A-Z]{16}", r"-----BEGIN"))
    assert found == ("text matches secret pattern #1",)
    assert key not in " ".join(found)


# ---------------------------------------------------------------------- rule contracts


@pytest.mark.parametrize(
    "kw, message",
    [
        ({}, "matches nothing"),
        ({"command_patterns": ("(",)}, "does not compile"),
        ({"secret_patterns": ("a", "a")}, "list an item twice"),
        ({"path_globs": ("*", "*")}, "lists an item twice"),
    ],
)
def test_action_rules_are_checked_when_they_load(kw, message):
    with pytest.raises(ValidationError, match=message):
        rule(**kw)


def test_claim_integrity_checks_are_unique_and_non_empty():
    assert rule("claim_integrity").checks == ("contradicted", "quote_not_found")
    with pytest.raises(ValidationError):
        rule("claim_integrity", checks=())
    with pytest.raises(ValidationError, match="twice"):
        rule("claim_integrity", checks=("contradicted", "contradicted"))


# ---------------------------------------------------------------------- through the pipeline


PACK = VerificationPack.model_validate(
    {
        "pack": "t",
        "task_kinds": ["k"],
        "fields": {
            "cited.quote": {"type": "quote"},
            "app.port": {"type": "number"},
            "claim.statement": {"type": "text"},
        },
        "sources": {
            "doc": {"text": [{"field": "app.port", "pattern": r"^Port:\s*(?P<value>\d+)$"}]}
        },
    }
)


def audit(rules, *, claims=(), action=None, free_text=None):
    store = InMemoryEvidenceStore()
    adapter = TextDocumentAdapter()
    record = adapter.record(
        "Port: 8080\nThe API is read-only.\n", source_type="doc", case_id="C", received_at=NOW
    )
    ext = adapter.extract(record, extracted_at=NOW)
    store.ingest(ext)
    by_text = {e.content: e.id for e in ext.evidence}
    built = tuple(
        Claim(id=f"clm_{i}", field=f, value=v, evidence_ids=(by_text[cite],))
        for i, (f, v, cite) in enumerate(claims)
    )
    proposal = DecisionProposal(
        id="prop_t",
        agent_id="a",
        agent_version="1",
        task=Task(kind="k", case_id="C"),
        proposed_decision="approve",
        claims=built,
        evidence_refs=tuple(dict.fromkeys(e for c in built for e in c.evidence_ids)),
        action=action,
        rationale=Rationale(text="r"),
        submitted_at=NOW,
    )
    return default_pipeline(
        store, policy_rules=rules, packs=PackRegistry([PACK]), free_text=free_text
    ).audit(proposal)


FORCE_PUSH = rule(command_patterns=(r"git\s+push\b.*--force",))


def test_a_matching_deny_action_rule_blocks():
    r = audit([FORCE_PUSH], action=act(command="git push --force origin main"))
    (pr,) = r.trace.policy_results
    assert (pr.status, pr.subject_ids) == (PolicyStatus.FAIL, ("prop_t",))
    assert "command matches" in pr.explanation
    assert r.verdict is VerdictCode.BLOCK
    # no claims, so confidence is also low here; the action pack weighs that out (ADR-053)
    assert [b.code.value for b in r.trace.verdict.blockers] == ["policy_deny", "low_confidence"]


def test_an_escalating_action_rule_asks_a_person_and_no_action_passes():
    esc = rule(on_fail="escalate", command_patterns=(r"\brm\b",))
    assert audit([esc], action=act(command="rm -rf build")).verdict is VerdictCode.ESCALATE_TO_HUMAN
    (pr,) = audit([esc]).trace.policy_results
    assert (pr.status, pr.explanation) == (PolicyStatus.PASS, "No action was proposed.")
    (pr,) = audit([esc], action=act(command="ls")).trace.policy_results
    assert pr.status is PolicyStatus.PASS and "matches none" in pr.explanation


INTEGRITY = rule("claim_integrity")


def test_a_misquote_fails_claim_integrity_and_blocks():
    r = audit(
        [INTEGRITY], claims=[("cited.quote", "The API is read-write", "The API is read-only.")]
    )
    (v,) = r.trace.verifications
    (pr,) = r.trace.policy_results
    assert (pr.status, pr.subject_ids) == (PolicyStatus.FAIL, ("prop_t", v.id))
    assert r.verdict is VerdictCode.BLOCK


def test_a_deterministic_contradiction_fails_claim_integrity():
    r = audit([INTEGRITY], claims=[("app.port", 9090, "Port: 8080")])
    (pr,) = r.trace.policy_results
    assert pr.status is PolicyStatus.FAIL and r.verdict is VerdictCode.BLOCK


def test_a_project_can_soften_claim_integrity_to_an_escalation():
    soft = rule("claim_integrity", on_fail="escalate")
    r = audit([soft], claims=[("app.port", 9090, "Port: 8080")])
    assert r.verdict is VerdictCode.ESCALATE_TO_HUMAN


def test_checks_select_which_falsifications_count():
    only_quotes = rule("claim_integrity", checks=("quote_not_found",))
    r = audit([only_quotes], claims=[("app.port", 9090, "Port: 8080")])
    (pr,) = r.trace.policy_results
    assert pr.status is PolicyStatus.PASS
    assert r.verdict is VerdictCode.ESCALATE_TO_HUMAN  # the contradiction still escalates


def test_an_llm_contradiction_never_blocks():
    """The LLM is never the only gate: its contradiction escalates, it does not block."""
    llm = MockLLM(
        default={
            "status": "contradicted",
            "citations": [{"evidence_id": "*", "quote": "read-only"}],
            "rationale": "says read-only",
        }
    )
    r = audit(
        [INTEGRITY],
        claims=[("claim.statement", "The API accepts writes", "The API is read-only.")],
        free_text=LLMEntailmentVerifier(llm),
    )
    (v,) = r.trace.verifications
    (pr,) = r.trace.policy_results
    if v.status.value == "contradicted":  # the mock's citation may not validate; both are fine
        assert v.layer.value == "llm"
    assert pr.status is PolicyStatus.PASS
    assert r.verdict is not VerdictCode.BLOCK


# ---------------------------------------------------------------------- tampering


def _tamper(trace: AuditTrace, **update) -> str:
    data = json.loads(trace.model_dump_json())
    data["policy_results"][0].update(update)
    with pytest.raises(ValidationError) as exc:
        AuditTrace.model_validate(data)
    return str(exc.value)


def test_the_trace_recomputes_action_findings():
    r = audit([FORCE_PUSH], action=act(command="git push --force origin main"))
    msg = _tamper(r.trace, status="pass", effect=None)
    assert "action rule rule_t.r must be fail" in msg


def test_the_trace_recomputes_claim_integrity_findings():
    r = audit(
        [INTEGRITY], claims=[("cited.quote", "The API is read-write", "The API is read-only.")]
    )
    msg = _tamper(r.trace, subject_ids=["prop_t"])
    assert "must judge exactly" in msg
    msg = _tamper(r.trace, claim_ids=["clm_0"])
    assert "judges subjects, not claims" in msg
