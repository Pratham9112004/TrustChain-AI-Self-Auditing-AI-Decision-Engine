"""Phase 5 demo: the decomposed, uncalibrated confidence score.

    uv run python -m demos.phase5_confidence

A clean loan file (``LOAN-0043``) goes through the real adapters, loan verification and
policy packs, and loan source priors. Every claim is supported, every rule passes, and
nothing conflicts or is missing, so the verdict is ALLOW: confidence 0.87, with the
only doubt coming from how reliable the sources are.

Then **one thing changes at a time**, and the demo shows which component moves:

- ``+unsupported claim``: the agent adds a claim that cites nothing (claim support);
- ``no priors``: the same file with no declared source priors (source reliability);
- ``unstable agent``: re-running the agent three more times gives deny, deny, approve
  (agreement); confidence alone now blocks approval;

and the two Phase 4 files are scored too: the conflicting file (conflict) and the thin
file (completeness and a flagged soft rule).

Every number is **uncalibrated**: a heuristic score, not a probability, until outcomes
calibrate it. Exit code 0 only if each variant lowers exactly the component it targets
and the overall score.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass

from core.contracts import AuditedDecision, Claim, Decision, DecisionProposal, VerdictCode
from core.engine import InMemoryEvidenceStore, default_pipeline
from core.evidence import Extraction
from core.evidence.reliability import SourceRegistry
from core.policy.pack import PolicyRegistry
from core.verification.pack import PackRegistry
from demos.phase4_policy import (
    EXTRACTED,
    PLUGINS,
    RECEIVED,
    SUBMITTED,
    _application,
    _paystub,
    _proposal,
    conflicting_file,
    thin_file,
)
from plugins.adapters import ApiResponseAdapter

CASE = "LOAN-0043"
PRIORS = PLUGINS / "source_priors" / "loan.yaml"


def _bureau(case: str, monthly_obligations: int) -> Extraction:
    api = ApiResponseAdapter("api.credit_bureau")
    record = api.record(
        method="GET",
        url=f"https://bureau.example.com/v2/soft-pull/{case}",
        status=200,
        body={
            "score": 720,
            "monthly_obligations": monthly_obligations,
            "has_default": False,
            "bankruptcy": False,
            "open_collections": 0,
        },
        case_id=case,
        received_at=RECEIVED,
    )
    return api.extract(record, extracted_at=EXTRACTED)


def clean_file(store: InMemoryEvidenceStore, *, extra_claim: bool = False) -> DecisionProposal:
    """Paystub, application and bureau agree; DTI 1500 / 5200 = 0.2885 < 0.43."""
    pay = _paystub(CASE)
    app = _application(
        CASE,
        employer="Northwind Traders",
        annual_income=62400,
        loan_amount=20000,
        monthly_debt=1500,
        purpose="Car",
    )
    bureau = _bureau(CASE, 1500)
    for x in (pay, app, bureau):
        store.ingest(x)
    claims = [
        Claim(
            id="clm_income",
            field="applicant.monthly_income",
            value=5200.0,
            unit="USD",
            evidence_ids=(pay.by_content("Gross pay").id,),
        ),
        Claim(
            id="clm_debt",
            field="applicant.monthly_debt",
            value=1500.0,
            unit="USD",
            evidence_ids=(bureau.by_pointer("/body/monthly_obligations").id,),
        ),
        Claim(
            id="clm_dti",
            field="applicant.dti",
            value=0.2885,
            derived_from=("clm_debt", "clm_income"),
            derivation="dti_v1",
        ),
        Claim(
            id="clm_score",
            field="bureau.credit_score",
            value=720,
            evidence_ids=(bureau.by_pointer("/body/score").id,),
        ),
        Claim(
            id="clm_amount",
            field="loan.amount",
            value=20000.0,
            unit="USD",
            evidence_ids=(app.by_pointer("/loan_amount").id,),
        ),
    ]
    if extra_claim:  # an assertion with nothing behind it
        claims.append(
            Claim(id="clm_tenure", field="applicant.employment_start", value="2019-01-01")
        )
    return _proposal(CASE, tuple(claims))


def rerun(p: DecisionProposal, decision: str, i: int) -> DecisionProposal:
    """What a re-run of the agent at temperature > 0 might have proposed instead."""
    return p.model_copy(update={"id": f"{p.id}_s{i}", "proposed_decision": Decision(decision)})


# ---------------------------------------------------------------------- the audits


@dataclass(frozen=True)
class Variant:
    name: str
    #: The component this variant is planted to lower (None for the baseline).
    target: str | None
    description: str


VARIANTS = (
    Variant("clean", None, "clean file: everything supported, nothing against it"),
    Variant("+unsupported claim", "claim_support", "adds a claim that cites nothing"),
    Variant("no priors", "source_reliability", "same file, no declared source priors"),
    Variant("unstable agent", "agreement", "3 re-runs: deny, deny, approve"),
    Variant("conflicting file", "conflict", "Phase 4 case A: debt and employer disputed"),
    Variant("thin file", "completeness", "Phase 4 case B: only the application row"),
)


def _pipeline(store: InMemoryEvidenceStore, priors: bool = True):
    return default_pipeline(
        store,
        policies=PolicyRegistry.from_dir(PLUGINS / "policy_packs"),
        packs=PackRegistry.from_dir(PLUGINS / "verification_packs"),
        reliability=SourceRegistry.from_yaml(PRIORS) if priors else SourceRegistry(),
        clock=lambda: SUBMITTED,
    )


def run() -> dict[str, AuditedDecision]:
    out: dict[str, AuditedDecision] = {}
    store = InMemoryEvidenceStore()
    p = clean_file(store)
    out["clean"] = _pipeline(store).audit(p)
    out["no priors"] = _pipeline(store, priors=False).audit(p)
    samples = [rerun(p, d, i) for i, d in enumerate(("deny", "deny", "approve"))]
    out["unstable agent"] = _pipeline(store).audit(p, samples)

    store = InMemoryEvidenceStore()
    out["+unsupported claim"] = _pipeline(store).audit(clean_file(store, extra_claim=True))

    store = InMemoryEvidenceStore()
    out["conflicting file"] = _pipeline(store).audit(conflicting_file(store))
    out["thin file"] = _pipeline(store).audit(thin_file(store))
    return out


def components(result: AuditedDecision) -> dict[str, float]:
    return {c.name: c.value for c in result.trace.verdict.confidence.components}


def mismatches(results: dict[str, AuditedDecision]) -> list[str]:
    """Each variant must lower its target component and the overall below the clean
    file's; the clean file must be allowed and every score labelled uncalibrated."""
    out: list[str] = []
    base = results["clean"]
    if base.verdict is not VerdictCode.ALLOW:
        out.append(f"clean: expected allow, got {base.verdict.name}")
    base_values, base_overall = components(base), base.trace.verdict.confidence.overall
    for v in VARIANTS:
        r = results[v.name]
        conf = r.trace.verdict.confidence
        if conf.is_probability:
            out.append(f"{v.name}: an uncalibrated score is labelled as a probability")
        if v.target is None:
            continue
        before = base_values.get(v.target, 1.0)  # agreement is absent (neutral) unsampled
        after = components(r).get(v.target)
        if after is None or after >= before:
            out.append(f"{v.name}: {v.target} should fall below {before}, got {after}")
        if conf.overall >= base_overall:
            out.append(f"{v.name}: overall {conf.overall} should fall below {base_overall}")
    if results["unstable agent"].verdict is not VerdictCode.ESCALATE_TO_HUMAN:
        out.append("unstable agent: expected escalation on confidence alone")
    return out


# ---------------------------------------------------------------------- rendering

ORDER = (
    "claim_support",
    "source_reliability",
    "agreement",
    "conflict",
    "completeness",
    "policy_flags",
)
SHORT = {
    "claim_support": "support",
    "source_reliability": "reliab.",
    "agreement": "agree",
    "conflict": "conflict",
    "completeness": "complete",
    "policy_flags": "flags",
}


def render_breakdown(result: AuditedDecision) -> str:
    conf = result.trace.verdict.confidence
    lines = [
        f"== {result.trace.proposal.id}: {result.verdict.name}, confidence "
        f"{conf.overall:.3f} ({conf.calibration.value}, {conf.method}), "
        f"threshold {conf.escalation_threshold}",
        "   overall = product of value ** weight:",
    ]
    for c in conf.components:
        refs = f"  [{', '.join(c.refs)}]" if c.refs else ""
        lines.append(f"   {c.name:<19} {c.value:.3f} ^ {c.weight:g}  {c.explanation}{refs}")
    lines.append(f"   source priors used: {conf.source_reliability} (hand-set, not learned)")
    return "\n".join(lines)


def render_table(results: dict[str, AuditedDecision]) -> str:
    head = f"{'variant':<20}" + "".join(f"{SHORT[n]:>9}" for n in ORDER) + "  overall  verdict"
    lines = [head, "-" * len(head)]
    for v in VARIANTS:
        r = results[v.name]
        vals = components(r)
        cells = "".join(
            f"{('*' if n == v.target else '') + format(vals[n], '.2f'):>9}"
            if n in vals
            else f"{'-':>9}"
            for n in ORDER
        )
        lines.append(
            f"{v.name:<20}{cells}  {r.trace.verdict.confidence.overall:>7.3f}  {r.verdict.name}"
        )
    lines.append("* = the component the variant was planted to lower; - = not measured")
    lines.append("All scores are UNCALIBRATED heuristics, not probabilities (until calibrated).")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    results = run()
    print(render_breakdown(results["clean"]))
    print()
    print(render_table(results))
    problems = mismatches(results)
    for problem in problems:
        print(f"MISMATCH {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
