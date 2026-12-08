"""The Stop hook's detector of undeclared decisions (ADR-068)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.verification.llm import LLMProviderError, MockLLM
from tests.ledger.test_captures import cap
from tests.trustchain.builders import T0, decision
from trustchain.claude_code import detect
from trustchain.claude_code.detect import (
    Change,
    category_of,
    changes,
    check_decision,
    deterministic_submissions,
    extract,
    installed_packages,
    uncovered,
    window_start,
)
from trustchain.config import DEFAULT_DECISION_FILES
from trustchain.submission import DecisionKind, Origin

FILES = DEFAULT_DECISION_FILES


@pytest.mark.parametrize(
    ("rel", "category"),
    [
        ("pyproject.toml", "dependencies"),
        ("svc/package.json", "dependencies"),
        ("requirements-dev.txt", "dependencies"),
        ("app/App.csproj", "dependencies"),
        (".github/workflows/ci.yml", "ci"),
        ("Dockerfile", "infrastructure"),
        ("deploy/prod.yaml", "infrastructure"),
        ("infra/main.tf", "infrastructure"),
        ("app/migrations/0002_x.py", "data_schema"),
        ("prisma/schema.prisma", "data_schema"),
        ("src/main.py", None),
        ("docs/ci.md", None),
        ("sub/.github/workflows/x.yml", None),
    ],
)
def test_category_of(rel, category):
    assert category_of(rel, FILES) == category


@pytest.mark.parametrize(
    ("command", "packages"),
    [
        ("uv add redis", ("redis",)),
        ("npm i -D left-pad lodash", ("left-pad", "lodash")),
        ("pip install -r requirements.txt", ()),
        ("npm install", ()),
        ("cd web && pnpm add zod; poetry add httpx", ("zod", "httpx")),
        ("dotnet add package Serilog", ("Serilog",)),
        ("go get example.com/m@v1", ("example.com/m@v1",)),
        ("uv pip install 'x>=1'", ("'x>=1'",)),
        ("pytest -q", ()),
    ],
)
def test_installed_packages(command, packages):
    assert installed_packages(command) == packages


def edit(call, path, *, ok=True):
    return cap(call, tool="Edit", target=path, ok=ok)


def test_changes_in_a_window(tmp_path):
    root = tmp_path.resolve()
    caps = [
        edit("1", str(root / "pyproject.toml")),
        edit("2", "pyproject.toml"),  # the same file again
        edit("3", str(root / "src" / "main.py")),  # not a decision file
        edit("4", str(root / ".trustchain" / "policy.yaml")),
        edit("5", str(tmp_path.parent / "elsewhere" / "Dockerfile")),  # outside the project
        edit("6", "Dockerfile", ok=False),  # failed
        cap("7", target="uv add redis"),
        cap("8", target="uv add redis"),  # the same command again
        cap("9", target="pytest -q"),
        cap("10", tool="Read", target="package.json"),
        cap("11", tool="Write", target=".github/workflows/ci.yml"),
        cap("12", target=None),
    ]
    found = changes(caps, root, FILES)
    assert [(c.id, c.category, c.what, c.path, c.names) for c in found] == [
        (
            "c1",
            "dependencies",
            "edited pyproject.toml",
            "pyproject.toml",
            ("pyproject.toml", "pyproject.toml"),
        ),
        ("c2", "dependencies", "ran `uv add redis`", None, ("redis",)),
        (
            "c3",
            "ci",
            "edited .github/workflows/ci.yml",
            ".github/workflows/ci.yml",
            (".github/workflows/ci.yml", "ci.yml"),
        ),
    ]
    long = cap("13", target="npm i " + "p" * 200)
    (c,) = changes([long], root, FILES)
    assert c.what.endswith("...`") and len(c.what) < 140


def change(cid="c1", category="dependencies", path="pyproject.toml", names=None):
    what = f"edited {path}" if path else "ran `uv add redis`"
    return Change(
        cid, category, what, path, names or ((path, path) if path else ("redis",)), "cap_x"
    )


def test_only_what_a_declared_decision_names_covers_a_change(tc):
    dep, pkg = change(), change("c2", path=None)
    ci = change("c3", "ci", ".github/workflows/ci.yml", (".github/workflows/ci.yml", "ci.yml"))
    plain = tc.submit(decision()).state.trace  # cites README.md only
    assert uncovered([dep, pkg, ci], [plain]) == [dep, pkg, ci], (
        "the case file holds pyproject.toml for every audit; that is not naming it"
    )
    cites = tc.submit(
        decision(
            title="Pin Python",
            claims=[{"statement": "s", "cites": [{"kind": "file", "path": "pyproject.toml"}]}],
        )
    ).state.trace
    assert uncovered([dep, pkg, ci], [cites]) == [pkg, ci]
    named = tc.submit(decision(title="Add Redis for caching")).state.trace
    assert uncovered([dep, pkg, ci], [named]) == [dep, ci]
    detected = tc.submit(decision(title="Add redis", origin=Origin.DETECTED)).state.trace
    assert uncovered([pkg], [detected]) == [pkg]  # a detected audit covers nothing
    short = change("c4", path=None, names=("rq",))
    assert uncovered([short], [tc.submit(decision(title="rq jobs")).state.trace]) == [short]


def test_an_action_audit_covers_its_own_command_and_paths(tc):
    from tests.trustchain.builders import action

    t = tc.submit(action("uv add redis")).state.trace
    assert uncovered([change("c1", path=None)], [t]) == []


def test_one_detected_decision_per_category():
    found = [
        change(),
        change("c2", path=None),
        change("c3", "infrastructure", "Dockerfile", ("Dockerfile", "Dockerfile")),
    ]
    subs = deterministic_submissions(found, "x" * (detect.MAX_MESSAGE + 50))
    assert [(s.kind, s.title) for s in subs] == [
        (
            DecisionKind.TECHNICAL,
            "Undeclared dependency change: pyproject.toml, ran `uv add redis`",
        ),
        (DecisionKind.ARCHITECTURE, "Undeclared infrastructure change: Dockerfile"),
    ]
    dep = subs[0]
    assert dep.origin is Origin.DETECTED
    assert dep.detected_from == ("edited pyproject.toml", "ran `uv add redis`")
    assert [c.statement for c in dep.claims] == ["The agent changed pyproject.toml."]
    assert dep.decision.endswith("...") and "final message (excerpt)" in dep.decision
    assert deterministic_submissions([], "m") == []
    (no_msg,) = deterministic_submissions([change()], None)
    assert "final message" not in no_msg.decision
    many = [change(f"c{i}", path=f"svc{i}/package.json") for i in range(40)]
    (big,) = deterministic_submissions(many, None)
    assert len(big.title) == 200 and big.title.endswith("...") and len(big.claims) == 10


# ---------------------------------------------------------------- LLM extraction

MESSAGE = "Done. I chose Redis for the cache because it is fast."
FOUND = {"c1": change()}


def item(**kw):
    data = {
        "kind": "architecture_decision",
        "title": "Redis cache",
        "decision": "Use Redis as the cache.",
        "evidence": ["c1"],
        "quote": "",
    }
    data.update(kw)
    return data


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        ("x", "not an object"),
        (item(kind="risky_action"), "unknown kind 'risky_action'"),
        (item(title=" "), "no title"),
        (item(decision=None), "no decision text"),
        (item(evidence=["c1", "c7"]), "cites changes that don't exist: c7"),
        (item(quote="I chose Postgres"), "its quote is not in the agent's final message"),
        (item(evidence=[], quote=""), "cites no change and quotes nothing"),
    ],
)
def test_an_unbacked_llm_decision_is_dropped(raw, why):
    assert check_decision(raw, FOUND, MESSAGE) == (None, why)


def test_a_backed_llm_decision_becomes_a_detected_submission():
    sub, why = check_decision(
        item(
            quote="I chose  Redis for the CACHE",
            rationale="fast",
            alternatives=["Memcached", 3],
            risks=["ops"],
            reversibility="irreversible",
            impact="huge",
        ),
        FOUND,
        MESSAGE,
    )
    assert why is None and sub.origin is Origin.DETECTED
    assert (sub.kind, sub.reversibility.value, sub.impact.value) == (
        DecisionKind.ARCHITECTURE,
        "irreversible",
        "medium",
    )
    assert [a.option for a in sub.alternatives] == ["Memcached"]
    assert [r.risk for r in sub.risks] == ["ops"]
    assert sub.rationale.endswith("as extracted: fast")
    assert sub.detected_from == (
        "edited pyproject.toml",
        'final message: "I chose  Redis for the CACHE"',
    )
    assert "The agent's final message says: \"I chose  Redis" in sub.decision
    quoted, _ = check_decision(item(evidence=[], quote="I chose Redis"), FOUND, MESSAGE)
    assert quoted.claims == () and quoted.rationale.endswith("as extracted: not stated")


def run_extract(answer, found=None, message=MESSAGE):
    llm = MockLLM({"s1": answer}, key_tag="session")
    found = [change()] if found is None else found
    return extract(llm, list(found), message, ["Use SQLite"], session="s1"), llm


def test_extract_keeps_at_most_three_and_reports_the_rest():
    answer = {"decisions": [item(title=f"d{i}") for i in range(4)] + [item(kind="x")]}
    ex, llm = run_extract(answer)
    assert [s.title for s in ex.submissions] == ["d0", "d1", "d2"]
    assert ex.dropped == ("#4: over the limit of 3 decisions", "#5: unknown kind 'x'")
    assert ex.failure is None
    (req,) = llm.requests
    body = req.messages[0].content
    assert "c1: edited pyproject.toml" in body and "- Use SQLite" in body
    assert req.response_schema == detect.RESPONSE_SCHEMA and req.tags == {"session": "s1"}


def test_extract_reads_a_fenced_answer_and_empty_inputs():
    ex, llm = run_extract('```json\n{"decisions": []}\n```', found=(), message=None)
    assert ex == detect.Extraction((), ())
    body = llm.requests[0].messages[0].content
    assert "(empty)" in body and "(none)" in body


@pytest.mark.parametrize(
    ("answer", "failure"),
    [
        ("not json", "was not valid JSON"),
        ('{"decisions": 3}', "has no decisions list"),
        ("[1]", "has no decisions list"),
    ],
)
def test_a_bad_extractor_answer_adds_nothing(answer, failure):
    ex, _ = run_extract(answer)
    assert ex.submissions == () and failure in ex.failure


def test_a_provider_failure_adds_nothing():
    class Down:
        def complete(self, request):
            raise LLMProviderError("timeout")

    ex = extract(Down(), [], MESSAGE, [], session="s1")
    assert ex.submissions == () and "timeout" in ex.failure


def test_window_start():
    assert window_start([]) is None
    caps = [cap("a", at=T0 + timedelta(minutes=5)), cap("b", at=T0)]
    assert window_start(caps) == T0
