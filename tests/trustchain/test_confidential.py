"""Confidentiality (ADR-059): each rule routes a record to private; when unsure, private;
an agent can only make a record more private."""

from __future__ import annotations

import pytest

from core.contracts import Visibility, VisibilityActor
from tests.trustchain.builders import action, clock, decision
from trustchain.collect import Collector
from trustchain.confidential import classify, secret_patterns
from trustchain.config import Confidentiality, Packs, ProjectPolicy

AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


def run(project, sub, policy=None):
    policy = policy or ProjectPolicy()
    packs = Packs(policy)
    vpack = packs.verification.for_task(sub.kind.value)
    collected = Collector(project, policy, vpack, clock()).collect(
        sub, agent_id="a", agent_version="1"
    )
    return classify(sub, collected, policy, secret_patterns(packs.policies))


def test_by_default_a_record_is_shared(project):
    assert run(project, decision()) == (
        Visibility.SHARED,
        VisibilityActor.AUDITOR,
        ("no confidentiality rule matched",),
    )


def test_the_agent_can_flag_a_decision_confidential(project):
    vis, actor, _ = run(project, decision(confidential=True))
    assert (vis, actor) == (Visibility.PRIVATE, VisibilityActor.AGENT)


@pytest.mark.parametrize(
    "files, sub, conf, reason",
    [
        (
            {"finance/plan.md": "Q3 numbers.\n"},
            decision(
                claims=[{"statement": "s", "cites": [{"kind": "file", "path": "finance/plan.md"}]}]
            ),
            Confidentiality(paths=("finance/*",)),
            "matches the confidential path 'finance/*'",
        ),
        ({}, action("cat secrets/key.pem"), None, None),
        (
            {},
            decision(rationale="This is part of the Acme acquisition."),
            Confidentiality(keywords=("acquisition",)),
            "confidential keyword 'acquisition'",
        ),
        ({}, action(f"export KEY={AWS}"), None, "secret pattern #1"),
        (
            {"cfg.ini": f"key = {AWS}\n"},
            decision(claims=[{"statement": "s", "cites": [{"kind": "file", "path": "cfg.ini"}]}]),
            None,
            "its text or evidence matches secret pattern #1",
        ),
        (
            {},
            decision(claims=[{"statement": "s", "cites": [{"kind": "file", "path": "gone.md"}]}]),
            None,
            "can't be ruled out",
        ),
    ],
)
def test_each_rule_routes_the_record_to_private(project, files, sub, conf, reason):
    for rel, text in files.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text(text, encoding="utf-8")
    policy = ProjectPolicy(confidential=conf) if conf else ProjectPolicy()
    vis, actor, reasons = run(project, sub, policy)
    if reason is None:  # an action path is only 'touched' when the action lists it
        assert vis is Visibility.SHARED
        return
    assert (vis, actor) == (Visibility.PRIVATE, VisibilityActor.AUDITOR)
    assert any(reason in r for r in reasons), reasons


def test_touched_action_paths_count_by_name_too(project):
    sub = action("rm id_rsa.pem", action={"tool": "Bash", "command": "rm x", "paths": ["k/id.pem"]})
    vis, _, reasons = run(project, sub)
    assert vis is Visibility.PRIVATE and "'*.pem'" in reasons[0]


def test_a_keyword_matches_whole_words_only(project):
    policy = ProjectPolicy(confidential=Confidentiality(keywords=("acme",)))
    assert run(project, decision(rationale="Acmeville is a town."), policy)[0] is Visibility.SHARED
    assert run(project, decision(rationale="For ACME."), policy)[0] is Visibility.PRIVATE


def test_a_project_can_keep_everything_private(project):
    policy = ProjectPolicy(confidential=Confidentiality(default="private"))
    assert run(project, decision(), policy)[2] == ("the project keeps audits private",)
