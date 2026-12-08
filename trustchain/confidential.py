"""Where an audit's record may live: shared with the team, or private (ADR-059).

A record is private when any of these holds, and shared only when none does:

- the agent flagged the decision as confidential (an agent can always make a record
  *more* private, never less);
- a path the decision cites or its action touches matches a confidential path glob;
- the decision's text mentions a confidential keyword;
- anything the record would contain (the decision's text, the action, every evidence
  excerpt) matches a secret pattern of the action pack: the record must not leak it;
- a citation could not be read, so its confidentiality can't be ruled out. When unsure,
  private.

Only a person (``trustchain audits share``) moves a private record to shared.
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from core.contracts import ActionRule, Visibility, VisibilityActor
from core.policy.pack import PolicyRegistry
from trustchain.collect import Collected
from trustchain.config import ProjectPolicy
from trustchain.submission import Submission

SECRET_RULE = "rule_action.no_secrets_in_writes"


def secret_patterns(policies: PolicyRegistry) -> tuple[str, ...]:
    pack = policies.for_task("risky_action")
    rule = pack.rule(SECRET_RULE) if pack is not None else None
    return rule.secret_patterns if isinstance(rule, ActionRule) else ()


def _texts(sub: Submission, collected: Collected) -> list[str]:
    texts = [sub.title, sub.decision, sub.rationale]
    texts += [a.option + " " + a.why_not for a in sub.alternatives]
    texts += [r.risk + " " + (r.mitigation or "") for r in sub.risks]
    texts += [c.statement for c in sub.claims]
    if sub.action is not None:
        texts += [sub.action.command or "", sub.action.content or "", *sub.action.paths]
    return texts


def classify(
    sub: Submission, collected: Collected, policy: ProjectPolicy, secrets: tuple[str, ...]
) -> tuple[Visibility, VisibilityActor, tuple[str, ...]]:
    if sub.confidential:
        return Visibility.PRIVATE, VisibilityActor.AGENT, ("the agent flagged it confidential",)
    reasons: list[str] = []
    conf = policy.confidential
    for rel in collected.touched:
        name = PurePosixPath(rel).name
        hit = next((g for g in conf.paths if fnmatchcase(rel, g) or fnmatchcase(name, g)), None)
        if hit:
            reasons.append(f"it involves {rel}, which matches the confidential path {hit!r}")
    texts = _texts(sub, collected)
    lowered = "\n".join(texts).casefold()
    for word in conf.keywords:
        if re.search(rf"(?<!\w){re.escape(word.casefold())}(?!\w)", lowered):
            reasons.append(f"it mentions the confidential keyword {word!r}")
    excerpts = [ev.content for ext in collected.extractions for ev in ext.evidence]
    for i, pattern in enumerate(secrets, start=1):
        if any(re.search(pattern, t) for t in (*texts, *excerpts)):
            reasons.append(f"its text or evidence matches secret pattern #{i}")
    if collected.problems:
        reasons.append("a citation could not be read, so its confidentiality can't be ruled out")
    if reasons:
        return Visibility.PRIVATE, VisibilityActor.AUDITOR, tuple(reasons)
    if conf.default is Visibility.PRIVATE:
        return Visibility.PRIVATE, VisibilityActor.AUDITOR, ("the project keeps audits private",)
    return Visibility.SHARED, VisibilityActor.AUDITOR, ("no confidentiality rule matched",)
