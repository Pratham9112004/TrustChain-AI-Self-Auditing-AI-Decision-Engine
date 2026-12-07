"""The Phase 9 report: what each domain plugin added, and what the run measured.

``plugin_table()`` is built from the shipped plugin files themselves (packs, priors,
attribution settings, outcome adapters, evidence adapters), so it cannot drift from
them; README.md embeds the same table and a test compares the two. ``write_report``
adds the run's numbers (``docs/reports/phase9_domains.md`` and ``phase9/cases.csv``).
"""

from __future__ import annotations

import csv
import io
import sys
from collections import Counter
from pathlib import Path

from core.attribution import AttributionRegistry
from core.evidence.reliability import SourceRegistry
from core.policy.pack import PolicyRegistry
from core.verification.pack import PackRegistry
from demos.phase9.common import PLUGINS, ROOT, DomainKit
from demos.phase9_domains import MODES, Phase9Run, kits, mismatches
from plugins.outcomes import default_outcome_adapters

#: The plugin files each domain added, relative to the repository root.
PLUGIN_FILES = {
    "refund": (
        "plugins/adapters/refund_case.py",
        "plugins/verification_packs/refund.yaml",
        "plugins/policy_packs/refund.yaml",
        "plugins/source_priors/refund.yaml",
        "plugins/outcomes/refund.py",
        "plugins/attribution/refund.yaml",
    ),
    "code_review": (
        "plugins/adapters/code_review_case.py",
        "plugins/verification_packs/code_review.yaml",
        "plugins/policy_packs/code_review.yaml",
        "plugins/source_priors/code_review.yaml",
        "plugins/outcomes/code_review.py",
        "plugins/attribution/code_review.yaml",
    ),
    "support_qa": (
        "plugins/adapters/support_case.py",
        "plugins/verification_packs/support_qa.yaml",
        "plugins/policy_packs/support_qa.yaml",
        "plugins/source_priors/support_qa.yaml",
        "plugins/outcomes/support_qa.py",
        "plugins/attribution/support_qa.yaml",
    ),
}


def _lines(rel: str) -> int:
    return len((ROOT / rel).read_text(encoding="utf-8").splitlines())


def _source_types(kit: DomainKit) -> str:
    from demos.phase9_domains import START

    found: dict[str, str] = {}
    for i in range(50):  # some sources appear only in some cases (retrieval, tool calls)
        for x in kit.ingest(kit.case(i), START):
            found.setdefault(x.source.source_type, x.adapter)
    adapter = type(kit.adapter).__name__  # type: ignore[attr-defined]
    return f"`{adapter}`: " + ", ".join(f"`{t}` ({a})" for t, a in sorted(found.items()))


def _policy(kit: DomainKit) -> str:
    pack = PolicyRegistry.from_dir(PLUGINS / "policy_packs").for_task(kit.task_kind)
    assert pack is not None
    kinds = Counter(r.kind for r in pack.rules)
    hard = sum(r.severity.value == "hard" for r in pack.rules)
    parts = ", ".join(f"{n} {k}" for k, n in sorted(kinds.items()))
    return f"{len(pack.rules)} rules ({hard} hard): {parts}"


def _verification(kit: DomainKit) -> str:
    pack = PackRegistry.from_dir(PLUGINS / "verification_packs").for_task(kit.task_kind)
    assert pack is not None
    material = sum(s.material is not None for s in pack.fields.values())
    types = Counter(s.type.value for s in pack.fields.values())
    out = (
        f"{len(pack.fields)} fields ({', '.join(f'{n} {t}' for t, n in sorted(types.items()))}),"
        f" {material} material; field maps for {len(pack.sources)} source types"
    )
    if pack.derivations:
        out += "; derivation " + ", ".join(
            f"`{n}` ({d.op.value})" for n, d in sorted(pack.derivations.items())
        )
    return out


def _priors(kit: DomainKit) -> str:
    reg = SourceRegistry.from_yaml(PLUGINS / "source_priors" / kit.priors_file)
    return ", ".join(f"`{p.source_type}` {p.prior.mean:.2f}" for p in reg.priors)


def _outcome(kit: DomainKit) -> str:
    adapter = default_outcome_adapters().get(kit.outcome_adapter)
    module = sys.modules[type(adapter).__module__]
    judged = "by content" if hasattr(adapter, "judge_proposal") else "by decision"
    target = getattr(module, "TARGET", "?")
    return f"`{adapter.name}`: target `{target}`, judged {judged}; {kit.outcome_text}"


def _attribution(kit: DomainKit) -> str:
    s = AttributionRegistry.from_dir(PLUGINS / "attribution").for_task(kit.task_kind)
    r = s.regret
    return (
        f"regret: wrong action {r.wrong_action:g}, needless block {r.needless_block:g},"
        f" needless escalation {r.needless_escalation:g}"
    )


def _size(name: str) -> str:
    files = PLUGIN_FILES[name]
    yaml = sum(_lines(f) for f in files if f.endswith(".yaml"))
    py = sum(_lines(f) for f in files if f.endswith(".py"))
    return f"{len(files)} files: {yaml} lines of YAML, {py} of Python"


def plugin_table(degrade_at: int = 150) -> str:
    """What each domain plugin added (Markdown), read from the shipped plugin files."""
    ks = kits(degrade_at)
    rows = [
        ("Task kind", lambda k: f"`{k.task_kind}`"),
        ("Evidence adapter (sources)", _source_types),
        ("Verification pack", _verification),
        ("Policy pack", _policy),
        ("Source priors (mean)", _priors),
        ("Outcome adapter", _outcome),
        ("Attribution settings", _attribution),
        ("Simulated world (`simulator/`)", lambda k: k.world_text),
        ("Agents (`demos/phase9/`)", lambda k: k.agents_text),
        ("Plugin size", lambda k: _size(k.name)),
        ("Domain code in `core/`", lambda k: "none"),
    ]
    head = "| Plugin | " + " | ".join(k.name for k in ks) + " |"
    sep = "|---|" + "---|" * len(ks)
    body = [f"| {label} | " + " | ".join(fn(k) for k in ks) + " |" for label, fn in rows]
    return "\n".join([head, sep, *body]) + "\n"


# ---------------------------------------------------------------------- the run's numbers


def cases_csv(r: Phase9Run) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        [
            "domain", "index", "case_id", "trace_id", "agent_version", "degraded", "proposed",
            "verdict", "mandated", "proposal_correct", "raw_confidence",
            "calibrated_confidence", "outcome_delay_days",
        ]
    )  # fmt: skip
    for d in r.domains:
        for x in d.rows:
            delay = ""
            if x.revealed_at is not None:
                delay = f"{(x.revealed_at - x.audited_at).total_seconds() / 86400:.2f}"
            w.writerow(
                [
                    d.name, x.index, x.case_id, x.trace_id, x.agent_version, int(x.degraded),
                    x.proposed, x.verdict.value, int(x.mandated),
                    "" if x.correct is None else int(x.correct), f"{x.raw:.6f}",
                    "" if x.calibrated is None else f"{x.calibrated:.6f}", delay,
                ]
            )  # fmt: skip
    return buf.getvalue()


def report_md(r: Phase9Run) -> str:
    names = [d.name for d in r.domains]
    problems = mismatches(r)
    L: list[str] = [
        "# Phase 9: three agents in three domains, one auditor",
        "",
        "Generated by `uv run python -m demos.phase9_domains --report docs/reports`; a slow",
        "test regenerates it and compares, so the numbers cannot be edited by hand. Synthetic",
        f"data: {r.n} cases per domain, one source per domain degrades at case {r.degrade_at}.",
        "",
        "## What each plugin added",
        "",
        "Everything domain-specific lives in these files; the core has no domain code.",
        "",
        plugin_table(r.degrade_at).rstrip("\n"),
        "",
        "## One pipeline",
        "",
        f"One `AuditPipeline` (auditor `{r.auditor}`), built once from the shipped plugin",
        "directories, audited all three streams, interleaved on one simulated clock. Each",
        "deployment only swapped in the source reliability it had learned"
        f" (shared stage objects: {'yes' if r.shared_stages else 'NO'}).",
        "",
        "| Domain | Policy pack | Verification pack |",
        "|---|---|---|",
    ]
    for d in r.domains:
        for _, policy, pack in sorted(d.versions, key=str):
            L.append(f"| {d.name} | `{policy}` | `{pack}` |")
    L += [
        "",
        "## Results",
        "",
        "| | " + " | ".join(names) + " |",
        "|---|" + "---|" * len(names),
    ]

    def row(label: str, values: list[object]) -> None:
        L.append(f"| {label} | " + " | ".join(str(v) for v in values) + " |")

    from core.contracts import VerdictCode

    for code in VerdictCode:
        row(f"verdict {code.value}", [d.verdicts().get(code.value, 0) for d in r.domains])
    counts = [d.outcome_counts() for d in r.domains]
    for key, label in (
        ("judged", "judged outcomes"),
        ("wrong_proposals", "wrong proposals"),
        ("wrong_caught", "wrong, caught (escalated or blocked)"),
        ("wrong_executed", "wrong, executed"),
        ("right_stopped", "right, stopped (not by a mandating rule)"),
    ):
        row(label, [c[key] for c in counts])
    regret = [d.regret() for d in r.domains]
    row("regret with the auditor", [a for a, _ in regret])
    row("regret if every proposal had executed", [u for _, u in regret])
    delays = [d.delays() for d in r.domains]
    row("outcomes revealed", [f"{x['revealed_share']:.0%}" for x in delays])
    row("mean / max outcome delay (days)", [
        f"{x['mean_delay_days']} / {x['max_delay_days']}" for x in delays
    ])  # fmt: skip
    row("outcomes outstanding per audit (mean)", [x["mean_pending"] for x in delays])
    cal = [d.calibration_error() for d in r.domains]
    row("ECE raw score / shown confidence", [f"{a} / {b}" for a, b in cal])
    L += [
        "",
        "Regret uses each domain's attribution costs; escalations a mandating rule requires",
        "(human approval above a limit, a forbidden decision) cost nothing. *Shown* is the",
        "calibrated probability once a model is active (a prequential forecast), else the",
        "raw score. The auditor sees each outcome only when it arrives.",
        "",
        "## Learning under delayed outcomes",
        "",
        "Learned reliability (posterior mean) per source type, just before the first",
        "outcome of a case audited after the degradation arrived, and at the end:",
        "",
        "| Domain | Source type | Before | End | Change |",
        "|---|---|---|---|---|",
    ]
    for d in r.domains:
        shift = d.reliability_shift()
        if shift is None:
            continue
        before, after = shift
        for t in sorted(after):
            b = before.get(t, after[t])
            mark = " (degrades)" if t == d.kit.degrading else ""
            L.append(f"| {d.name} | `{t}`{mark} | {b:.3f} | {after[t]:.3f} | {after[t] - b:+.3f} |")
    L += [
        "",
        "## Error attribution",
        "",
        "Every judged audit that cost regret or carried a wrong proposal, attributed in both",
        "modes. Primary cause per audit:",
        "",
        "| Domain | Mode | Attributed | Primary causes |",
        "|---|---|---|---|",
    ]
    for d in r.domains:
        for mode in MODES:
            if mode not in d.attributions:
                continue
            causes = ", ".join(f"{k} {v}" for k, v in sorted(d.causes(mode).items()))
            n = len(d.attributions[mode].attributions)
            L.append(f"| {d.name} | {mode} | {n} | {causes or 'none'} |")
    L += [
        "",
        "Verdict regret blamed on BAD_EVIDENCE, by source type (simulator truth):",
        "",
    ]
    for d in r.domains:
        by = d.bad_evidence_by_source("simulator_truth")
        L.append(f"- {d.name}: " + (", ".join(f"`{t}` {v}" for t, v in by.items()) or "none"))
    L += [
        "",
        "## Acceptance (pre-registered in docs/PHASE9_DECISIONS.md)",
        "",
    ]
    if problems:
        L += ["**Failed:**", ""] + [f"- {p}" for p in problems]
    else:
        L.append("**Passed.** Every pre-registered check holds.")
    logs = ", ".join(f"{d.name} {'OK' if d.log and d.log.ok else 'FAILED'}" for d in r.domains)
    replays = sum(len(d.replays) for d in r.domains)
    identical = sum(v == "identical" for d in r.domains for v in d.replays.values())
    L += [
        "",
        f"Logs: {logs}. Replays through the CLI's plugin catalog: {identical} of {replays}"
        " identical.",
        "",
        "## Limits",
        "",
        "- The worlds, agents and their bugs are made up, and the error rates were set by",
        "  hand. The run shows the plugin boundary holds and the machinery works across",
        "  domains, not how any real refund desk, CI system or support bot behaves.",
        "- Each domain is its own deployment. One deployment serving several task kinds",
        "  would pool calibration across them (the calibrator is per deployment, not per",
        "  task kind); source reliability would be fine (source types are namespaced).",
        "- Denied refunds and held-back changes get outcomes here because the simulator",
        "  knows the counterfactual; a real deployment mostly would not (selective labels).",
        "- Support feedback arrives for 65% of answers, and only for customers who come",
        "  back: the judged answers are not a random sample of all answers.",
        "- Only structured claims are checked. The support answer's free text is the",
        "  rationale; an LLM verifier (Layer 2) would be needed to check it.",
        "",
    ]
    return "\n".join(L)


def write_report(r: Phase9Run, directory: Path) -> list[Path]:
    (directory / "phase9").mkdir(parents=True, exist_ok=True)
    md = directory / "phase9_domains.md"
    md.write_text(report_md(r), encoding="utf-8", newline="\n")
    data = directory / "phase9" / "cases.csv"
    data.write_text(cases_csv(r), encoding="utf-8", newline="\n")
    return [md, data]
