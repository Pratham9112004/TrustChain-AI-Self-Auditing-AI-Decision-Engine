"""Phase 4 demo: policy rules, conflicting evidence and ranked missing information.

    uv run python -m demos.phase4_policy

Two loan applications go through the real adapters, verification pack, policy pack
(``plugins/policy_packs/loan.yaml``) and source priors (``plugins/source_priors/loan.yaml``).
In both, an agent proposes to approve.

**Case A: a conflicting file.**

- The applicant typed a monthly debt of 1,200 USD into the application; the credit
  bureau reports 2,400 USD. The bureau's prior is far stronger, so the vote resolves the
  conflict for the bureau. The debt-to-income ratio, derived once per debt reading,
  follows: 0.4615, over the 43% cap. The agent's debt and DTI claims rest on the
  losing reading, so they are *outweighed*.
- The paystub names one employer and the application another. Paystub against
  application is not a clear margin under the pack's ``min_margin``: UNRESOLVED.
- The loan is above 50,000 USD (needs a person), and the agent ran a hard credit pull,
  which the pack forbids.

**Case B: a thin file.** Only the application row: no paystub, no bureau report, no
declared debt. The agent's income claim cites the application's *annual* income line, so
it is not verified. The ranked missing-information report puts the monthly income first:
it alone would clear four blockers (its two rules, the DTI rule, its own item). Debt and
credit score clear two each and both feed a rule that can deny, so the field name breaks
the tie. The name only lacks a second source, and its rule only flags: last.

The decide stage is still the stub (any blocker escalates); this demo shows the findings
it will decide on. Exit code 0 only if every finding is the one planted.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from core.contracts import (
    AuditedDecision,
    Claim,
    DecisionProposal,
    Rationale,
    Task,
    ToolCall,
    ToolCallStatus,
)
from core.engine import InMemoryEvidenceStore, default_pipeline
from core.evidence import Extraction
from core.evidence.reliability import SourceRegistry
from core.policy.pack import PolicyRegistry
from core.verification.pack import PackRegistry
from plugins.adapters import (
    ApiResponseAdapter,
    DbRowAdapter,
    TextDocumentAdapter,
    ToolOutputAdapter,
)

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"
RECEIVED = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
EXTRACTED = datetime(2026, 12, 4, 8, 0, 5, tzinfo=UTC)
SUBMITTED = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)

PAYSTUB = """\
Northwind Traders - Payroll
Employee: Jane Doe
Employer: Northwind Traders
Employment start: 2021-03-01
Gross pay (monthly): 5,200.00 USD
"""

#: What each case was planted to show: rule -> status; conflicts by field -> resolved;
#: missing information as (rank, field, reason).
EXPECTED: dict[str, dict] = {
    "A": {
        "rules": {
            "rule_loan.income_established": "pass",
            "rule_loan.income_on_paystub": "pass",
            "rule_loan.max_dti": "fail",
            "rule_loan.min_credit_score": "pass",
            "rule_loan.large_loan_review": "fail",
            "rule_loan.identity_corroborated": "pass",
            "rule_loan.no_auto_deny": "pass",
            "rule_loan.no_hard_pull": "fail",
        },
        "conflicts": {
            "applicant.dti": True,
            "applicant.employer": False,
            "applicant.monthly_debt": True,
        },
        "outweighed": ["clm_debt", "clm_dti"],
        "missing": [],
    },
    "B": {
        "rules": {
            "rule_loan.income_established": "fail",
            "rule_loan.income_on_paystub": "not_evaluable",
            "rule_loan.max_dti": "not_evaluable",
            "rule_loan.min_credit_score": "not_evaluable",
            "rule_loan.large_loan_review": "pass",
            "rule_loan.identity_corroborated": "fail",
            "rule_loan.no_auto_deny": "pass",
            "rule_loan.no_hard_pull": "pass",
        },
        "conflicts": {},
        "outweighed": [],
        "missing": [
            (1, "applicant.monthly_income", "unverified"),
            (2, "applicant.monthly_debt", "absent"),
            (3, "bureau.credit_score", "absent"),
            (4, "applicant.name", "uncorroborated"),
        ],
    },
}


# ---------------------------------------------------------------------- the case files


def _paystub(case: str) -> Extraction:
    text = TextDocumentAdapter()
    record = text.record(PAYSTUB, source_type="paystub", case_id=case, received_at=RECEIVED)
    return text.extract(record, extracted_at=EXTRACTED)


def _application(case: str, **row: object) -> Extraction:
    db = DbRowAdapter("loan_applications", ["application_id"])
    record = db.record(
        {"application_id": case, "applicant_name": "Jane Doe", "currency": "USD", **row},
        case_id=case,
        received_at=RECEIVED,
    )
    return db.extract(record, extracted_at=EXTRACTED)


def _bureau(case: str) -> Extraction:
    api = ApiResponseAdapter("api.credit_bureau")
    record = api.record(
        method="GET",
        url=f"https://bureau.example.com/v2/soft-pull/{case}",
        status=200,
        body={
            "score": 700,
            "monthly_obligations": 2400,
            "has_default": False,
            "bankruptcy": False,
            "open_collections": 0,
        },
        case_id=case,
        received_at=RECEIVED,
    )
    return api.extract(record, extracted_at=EXTRACTED)


def _hard_pull(case: str) -> Extraction:
    tool = ToolOutputAdapter("credit_bureau.hard_pull")
    record = tool.record(
        {"inquiry_id": "INQ-77", "type": "hard"}, case_id=case, received_at=RECEIVED
    )
    return tool.extract(record, extracted_at=EXTRACTED)


def _proposal(case: str, claims: tuple[Claim, ...], **extra: object) -> DecisionProposal:
    return DecisionProposal(
        id=f"prop_{case.lower().replace('-', '_')}",
        agent_id="mock-underwriter",
        agent_version="0.4.0",
        task=Task(kind="loan_underwriting", case_id=case),
        proposed_decision="approve",
        claims=claims,
        evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
        rationale=Rationale(
            text="Affordable and creditworthy; approve.", cited_ids=("clm_income",)
        ),
        submitted_at=SUBMITTED,
        **extra,
    )


def conflicting_file(store: InMemoryEvidenceStore) -> DecisionProposal:
    case = "LOAN-0041"
    pay = _paystub(case)
    app = _application(
        case,
        employer="Contoso Ltd",
        annual_income=62400,
        loan_amount=60000,
        monthly_debt=1200,
        purpose="Home renovation",
    )
    bureau, pull = _bureau(case), _hard_pull(case)
    for x in (pay, app, bureau, pull):
        store.ingest(x)
    claims = (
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
            value=1200.0,
            unit="USD",
            evidence_ids=(app.by_pointer("/monthly_debt").id,),
        ),
        Claim(
            id="clm_dti",
            field="applicant.dti",
            value=0.2308,
            derived_from=("clm_debt", "clm_income"),
            derivation="dti_v1",
        ),
        Claim(
            id="clm_score",
            field="bureau.credit_score",
            value=700,
            evidence_ids=(bureau.by_pointer("/body/score").id,),
        ),
        Claim(
            id="clm_amount",
            field="loan.amount",
            value=60000.0,
            unit="USD",
            evidence_ids=(app.by_pointer("/loan_amount").id,),
        ),
        Claim(
            id="clm_employer",
            field="applicant.employer",
            value="Contoso Ltd",
            evidence_ids=(app.by_pointer("/employer").id,),
        ),
    )
    pull_call = ToolCall(
        id="tc_hard_pull",
        tool="credit_bureau.hard_pull",
        called_at=RECEIVED,
        status=ToolCallStatus.OK,
        output_hash=pull.source.content_hash,
        result_source_ids=(pull.source.id,),
    )
    return _proposal(case, claims, tool_calls=(pull_call,))


def thin_file(store: InMemoryEvidenceStore) -> DecisionProposal:
    case = "LOAN-0042"
    app = _application(case, annual_income=62400, loan_amount=20000, purpose="Car")
    store.ingest(app)
    claims = (
        Claim(
            id="clm_income",
            field="applicant.monthly_income",
            value=5200.0,
            unit="USD",
            evidence_ids=(app.by_pointer("/annual_income").id,),  # the wrong field
        ),
        Claim(
            id="clm_amount",
            field="loan.amount",
            value=20000.0,
            unit="USD",
            evidence_ids=(app.by_pointer("/loan_amount").id,),
        ),
    )
    return _proposal(case, claims)


# ---------------------------------------------------------------------- the audit


def run() -> dict[str, AuditedDecision]:
    store = InMemoryEvidenceStore()
    proposals = {"A": conflicting_file(store), "B": thin_file(store)}
    pipeline = default_pipeline(
        store,
        policies=PolicyRegistry.from_dir(PLUGINS / "policy_packs"),
        packs=PackRegistry.from_dir(PLUGINS / "verification_packs"),
        reliability=SourceRegistry.from_yaml(PLUGINS / "source_priors" / "loan.yaml"),
        clock=lambda: SUBMITTED,
    )
    return {k: pipeline.audit(p) for k, p in proposals.items()}


def outweighed(result: AuditedDecision) -> list[str]:
    return sorted(
        {c for cf in result.trace.conflicts for c in cf.rejected_claim_ids}
        & {c.id for c in result.trace.proposal.claims}
    )


def render(name: str, result: AuditedDecision) -> str:
    t = result.trace
    v = t.component_versions
    lines = [
        f"== Case {name}: audit of {t.proposal.id} (case {t.case_id})",
        f"   policy {v.policy_pack}, priors {v.source_priors}",
        "",
        "   -- Policy",
    ]
    for r in t.policy_results:
        lines.append(f"   {r.status.value.upper():<13} {r.rule_id}")
        lines.append(f"   {'':<13} {r.explanation}")
    lines += ["", "   -- Conflicts"]
    for cf in t.conflicts:
        lines.append(f"   {'RESOLVED' if cf.resolved else 'UNRESOLVED':<13} {cf.description}")
    if not t.conflicts:
        lines.append("   none")
    if out := outweighed(result):
        lines.append(f"   agent claims on a losing side: {', '.join(out)}")
    lines += ["", "   -- Missing information, most decisive first"]
    for m in t.missing_info:
        lines.append(
            f"   #{m.rank} {m.field} ({m.reason.value}, {m.impact.value}); "
            f"would clear {len(m.would_clear)} blocker(s); unblocks: {m.unblocks}"
        )
        lines.append(f"      {m.description}")
    if not t.missing_info:
        lines.append("   none")
    lines += [
        "",
        f"   -- Verdict: agent proposed {t.verdict.proposed_decision.value}, "
        f"auditor says {t.verdict.decision.value}",
        "   blockers: "
        + ", ".join(f"{b.code.value}({b.subject or '-'})" for b in t.verdict.blockers),
    ]
    return "\n".join(lines)


def mismatches(results: dict[str, AuditedDecision]) -> list[str]:
    out = []
    for name, want in EXPECTED.items():
        t = results[name].trace
        rules = {r.rule_id: r.status.value for r in t.policy_results}
        if rules != want["rules"]:
            out.append(f"case {name}: rules {rules}")
        conflicts = {f: cf.resolved for cf in t.conflicts for f in cf.fields}
        if conflicts != want["conflicts"]:
            out.append(f"case {name}: conflicts {conflicts}")
        if outweighed(results[name]) != want["outweighed"]:
            out.append(f"case {name}: outweighed {outweighed(results[name])}")
        missing = [(m.rank, m.field, m.reason.value) for m in t.missing_info]
        if missing != want["missing"]:
            out.append(f"case {name}: missing {missing}")
    return out


def main(argv: Sequence[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    results = run()
    for name, result in results.items():
        print(render(name, result))
        print()
    problems = mismatches(results)
    for p in problems:
        print(f"MISMATCH {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
