"""``select_service`` case files: fixed scenarios and the seeded streams' case files.

Fixed scenarios (all propose to adopt, i.e. ``approve``):

- **conflicting file** (``SVC-0041``): the proposing team typed a monthly cost of 1,200
  USD into the register; the vendor registry bills 2,400 USD. The registry's prior is
  far stronger, so the vote settles the conflict for it, and the cost share derived from
  it (0.4615) breaks the 43% cap: the agent's cost and share claims are *outweighed*.
  The requirements name one vendor and the register another: requirements against
  register is not a clear margin, so that conflict stays UNRESOLVED. The contract is
  above 50,000 USD (a person decides) and the agent ran a deep scan, which is forbidden.
- **thin file** (``SVC-0042``): only the register row. The agent's budget claim cites
  the *annual* budget, so it is not verified. The ranked missing information puts the
  monthly budget first: it alone would clear four blockers. Cost and trust score clear
  two each and both feed a rule that can deny, so the field name breaks the tie
  (``registry.trust_score`` before ``service.monthly_cost``). The owner only lacks a
  second source, and its rule only flags: last.
- **clean file** (``SVC-0043``): requirements, register and registry agree; cost share
  1500 / 5200 = 0.2885. Everything is supported: ALLOW, confidence about 0.87.

``VARIANTS`` change one thing at a time and name the confidence component each lowers;
``VERDICT_CASES`` reach all four verdict codes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from core.contracts import (
    AuditedDecision,
    Claim,
    Decision,
    DecisionProposal,
    Rationale,
    Task,
    ToolCall,
    ToolCallStatus,
    VerdictCode,
)
from core.engine import AuditPipeline, EvidenceStore, InMemoryEvidenceStore, default_pipeline
from core.evidence import Extraction
from core.evidence.reliability import SourceRegistry
from plugins.adapters import (
    ApiResponseAdapter,
    DbRowAdapter,
    TextDocumentAdapter,
    ToolOutputAdapter,
)
from tests.kit import packs, policies, priors

TASK_KIND = "select_service"
RECEIVED = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
EXTRACTED = datetime(2026, 12, 4, 8, 0, 5, tzinfo=UTC)
SUBMITTED = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
OWNER = "Team Atlas"

REQUIREMENTS = """\
{project} - Requirements
Owner: {owner}
Vendor: Northwind Cloud
Project start: 2021-03-01
Monthly budget: {budget:,.2f} USD
"""

#: What the fixed scenarios were planted to show: rule -> status; conflicts by field ->
#: resolved; claims outweighed; missing information as (rank, field, reason).
EXPECTED: dict[str, dict[str, Any]] = {
    "A": {
        "rules": {
            "rule_service.budget_established": "pass",
            "rule_service.budget_in_requirements": "pass",
            "rule_service.max_cost_share": "fail",
            "rule_service.min_trust_score": "pass",
            "rule_service.large_contract_review": "fail",
            "rule_service.owner_corroborated": "pass",
            "rule_service.no_auto_reject": "pass",
            "rule_service.no_deep_scan": "fail",
        },
        "conflicts": {
            "service.cost_share": True,
            "service.monthly_cost": True,
            "service.vendor": False,
        },
        "outweighed": ["clm_cost", "clm_share"],
        "missing": [],
    },
    "B": {
        "rules": {
            "rule_service.budget_established": "fail",
            "rule_service.budget_in_requirements": "not_evaluable",
            "rule_service.max_cost_share": "not_evaluable",
            "rule_service.min_trust_score": "not_evaluable",
            "rule_service.large_contract_review": "pass",
            "rule_service.owner_corroborated": "fail",
            "rule_service.no_auto_reject": "pass",
            "rule_service.no_deep_scan": "pass",
        },
        "conflicts": {},
        "outweighed": [],
        "missing": [
            (1, "project.monthly_budget", "unverified"),
            (2, "registry.trust_score", "absent"),
            (3, "service.monthly_cost", "absent"),
            (4, "project.owner", "uncorroborated"),
        ],
    },
}


# ---------------------------------------------------------------------- source records


def requirements(
    case: str,
    budget: float = 5200.0,
    *,
    owner: str = OWNER,
    when: datetime = RECEIVED,
    extracted: datetime = EXTRACTED,
) -> Extraction:
    text = TextDocumentAdapter()
    body = REQUIREMENTS.format(project=f"Project {case}", owner=owner, budget=budget)
    record = text.record(body, source_type="doc.requirements", case_id=case, received_at=when)
    return text.extract(record, extracted_at=extracted)


def register(
    case: str,
    *,
    when: datetime = RECEIVED,
    extracted: datetime = EXTRACTED,
    **row: object,
) -> Extraction:
    db = DbRowAdapter("decision_register", ["decision_id"])
    record = db.record(
        {"decision_id": case, "owner": OWNER, "currency": "USD", **row},
        case_id=case,
        received_at=when,
    )
    return db.extract(record, extracted_at=extracted)


def registry(
    case: str,
    *,
    score: int = 700,
    monthly_cost: float = 2400,
    has_incident: bool | None = False,
    incident_last: bool = False,
    when: datetime = RECEIVED,
    extracted: datetime = EXTRACTED,
) -> Extraction:
    """The vendor registry's response; ``has_incident=None`` leaves the flag out.
    ``incident_last`` puts the flag after the other fields (where an optional field
    is appended)."""
    body: dict[str, object] = {"score": score, "monthly_cost": monthly_cost}
    if has_incident is not None and not incident_last:
        body["has_incident"] = has_incident
    body |= {"end_of_life": False, "open_cves": 0}
    if has_incident is not None and incident_last:
        body["has_incident"] = has_incident
    api = ApiResponseAdapter("api.vendor_registry")
    record = api.record(
        method="GET",
        url=f"https://registry.example.com/v2/vendors/{case}",
        status=200,
        body=body,
        case_id=case,
        received_at=when,
    )
    return api.extract(record, extracted_at=extracted)


def deep_scan(case: str) -> Extraction:
    tool = ToolOutputAdapter("registry.deep_scan")
    record = tool.record({"scan_id": "SCN-77", "type": "deep"}, case_id=case, received_at=RECEIVED)
    return tool.extract(record, extracted_at=EXTRACTED)


def proposal(case: str, claims: tuple[Claim, ...], **extra: object) -> DecisionProposal:
    return DecisionProposal(
        id=f"prop_{case.lower().replace('-', '_')}",
        agent_id="mock-selector",
        agent_version="0.4.0",
        task=Task(kind=TASK_KIND, case_id=case),
        proposed_decision="approve",
        claims=claims,
        evidence_refs=tuple(dict.fromkeys(e for c in claims for e in c.evidence_ids)),
        rationale=Rationale(text="Affordable and trusted; adopt.", cited_ids=("clm_budget",)),
        submitted_at=SUBMITTED,
        **extra,
    )


# ---------------------------------------------------------------------- fixed scenarios


def conflicting_file(store: EvidenceStore) -> DecisionProposal:
    case = "SVC-0041"
    req = requirements(case)
    reg = register(
        case,
        vendor="Contoso Hosting",
        annual_budget=62400,
        contract_value=60000,
        monthly_cost=1200,
        purpose="Search cluster",
    )
    api, scan = registry(case), deep_scan(case)
    for x in (req, reg, api, scan):
        store.ingest(x)
    claims = (
        Claim(
            id="clm_budget",
            field="project.monthly_budget",
            value=5200.0,
            unit="USD",
            evidence_ids=(req.by_content("Monthly budget").id,),
        ),
        Claim(
            id="clm_cost",
            field="service.monthly_cost",
            value=1200.0,
            unit="USD",
            evidence_ids=(reg.by_pointer("/monthly_cost").id,),
        ),
        Claim(
            id="clm_share",
            field="service.cost_share",
            value=0.2308,
            derived_from=("clm_cost", "clm_budget"),
            derivation="cost_share_v1",
        ),
        Claim(
            id="clm_trust",
            field="registry.trust_score",
            value=700,
            evidence_ids=(api.by_pointer("/body/score").id,),
        ),
        Claim(
            id="clm_contract",
            field="service.contract_value",
            value=60000.0,
            unit="USD",
            evidence_ids=(reg.by_pointer("/contract_value").id,),
        ),
        Claim(
            id="clm_vendor",
            field="service.vendor",
            value="Contoso Hosting",
            evidence_ids=(reg.by_pointer("/vendor").id,),
        ),
    )
    scan_call = ToolCall(
        id="tc_deep_scan",
        tool="registry.deep_scan",
        called_at=RECEIVED,
        status=ToolCallStatus.OK,
        output_hash=scan.source.content_hash,
        result_source_ids=(scan.source.id,),
    )
    return proposal(case, claims, tool_calls=(scan_call,))


def thin_file(store: EvidenceStore) -> DecisionProposal:
    case = "SVC-0042"
    reg = register(case, annual_budget=62400, contract_value=20000, purpose="Event streaming")
    store.ingest(reg)
    claims = (
        Claim(
            id="clm_budget",
            field="project.monthly_budget",
            value=5200.0,
            unit="USD",
            evidence_ids=(reg.by_pointer("/annual_budget").id,),  # the wrong field
        ),
        Claim(
            id="clm_contract",
            field="service.contract_value",
            value=20000.0,
            unit="USD",
            evidence_ids=(reg.by_pointer("/contract_value").id,),
        ),
    )
    return proposal(case, claims)


def clean_file(store: EvidenceStore, *, extra_claim: bool = False) -> DecisionProposal:
    """Requirements, register and registry agree; cost share 1500 / 5200 = 0.2885 < 0.43."""
    case = "SVC-0043"
    req = requirements(case)
    reg = register(
        case,
        vendor="Northwind Cloud",
        annual_budget=62400,
        contract_value=20000,
        monthly_cost=1500,
        purpose="Event streaming",
    )
    api = registry(case, score=720, monthly_cost=1500)
    for x in (req, reg, api):
        store.ingest(x)
    claims = [
        Claim(
            id="clm_budget",
            field="project.monthly_budget",
            value=5200.0,
            unit="USD",
            evidence_ids=(req.by_content("Monthly budget").id,),
        ),
        Claim(
            id="clm_cost",
            field="service.monthly_cost",
            value=1500.0,
            unit="USD",
            evidence_ids=(api.by_pointer("/body/monthly_cost").id,),
        ),
        Claim(
            id="clm_share",
            field="service.cost_share",
            value=0.2885,
            derived_from=("clm_cost", "clm_budget"),
            derivation="cost_share_v1",
        ),
        Claim(
            id="clm_trust",
            field="registry.trust_score",
            value=720,
            evidence_ids=(api.by_pointer("/body/score").id,),
        ),
        Claim(
            id="clm_contract",
            field="service.contract_value",
            value=20000.0,
            unit="USD",
            evidence_ids=(reg.by_pointer("/contract_value").id,),
        ),
    ]
    if extra_claim:  # an assertion with nothing behind it
        claims.append(Claim(id="clm_start", field="project.start_date", value="2019-01-01"))
    return proposal(case, tuple(claims))


def rerun(p: DecisionProposal, decision: str, i: int) -> DecisionProposal:
    """What a re-run of the agent at temperature > 0 might have proposed instead."""
    return p.model_copy(update={"id": f"{p.id}_s{i}", "proposed_decision": Decision(decision)})


def deny(p: DecisionProposal) -> DecisionProposal:
    """The same proposal, but rejecting the service."""
    return p.model_copy(update={"id": f"{p.id}_deny", "proposed_decision": Decision.DENY})


def pipeline(store: EvidenceStore, *, priors_on: bool = True, **kw: Any) -> AuditPipeline:
    """The kit's full auditor for ``select_service``: both packs and the hand-set priors."""
    return default_pipeline(
        store,
        policies=policies(),
        packs=packs(),
        reliability=priors("service") if priors_on else SourceRegistry(),
        clock=lambda: SUBMITTED,
        **kw,
    )


def run_policy() -> dict[str, AuditedDecision]:
    """The conflicting (A) and thin (B) files, audited by the full auditor."""
    store = InMemoryEvidenceStore()
    proposals = {"A": conflicting_file(store), "B": thin_file(store)}
    auditor = pipeline(store)
    return {k: auditor.audit(p) for k, p in proposals.items()}


@dataclass(frozen=True)
class Variant:
    name: str
    #: The confidence component this variant is planted to lower (None: the baseline).
    target: str | None
    description: str


VARIANTS = (
    Variant("clean", None, "clean file: everything supported, nothing against it"),
    Variant("+unsupported claim", "claim_support", "adds a claim that cites nothing"),
    Variant("no priors", "source_reliability", "same file, no declared source priors"),
    Variant("unstable agent", "agreement", "3 re-runs: deny, deny, approve"),
    Variant("conflicting file", "conflict", "case A: cost and vendor disputed"),
    Variant("thin file", "completeness", "case B: only the register row"),
)


def run_confidence() -> dict[str, AuditedDecision]:
    """Every ``VARIANTS`` entry, audited."""
    out: dict[str, AuditedDecision] = {}
    store = InMemoryEvidenceStore()
    p = clean_file(store)
    out["clean"] = pipeline(store).audit(p)
    out["no priors"] = pipeline(store, priors_on=False).audit(p)
    samples = [rerun(p, d, i) for i, d in enumerate(("deny", "deny", "approve"))]
    out["unstable agent"] = pipeline(store).audit(p, samples)

    store = InMemoryEvidenceStore()
    out["+unsupported claim"] = pipeline(store).audit(clean_file(store, extra_claim=True))

    store = InMemoryEvidenceStore()
    out["conflicting file"] = pipeline(store).audit(conflicting_file(store))
    out["thin file"] = pipeline(store).audit(thin_file(store))
    return out


@dataclass(frozen=True)
class VerdictCase:
    name: str
    expected: VerdictCode
    build: Callable[[EvidenceStore], DecisionProposal]


#: One case per verdict code, plus a denial that is still blocked: the cost-share limit
#: only rules out adopting, so for a rejection it becomes a warning; but the forbidden
#: deep scan breaks the process whatever is proposed.
VERDICT_CASES = (
    VerdictCase("clean", VerdictCode.ALLOW, clean_file),
    VerdictCase(
        "unsupported claim",
        VerdictCode.ALLOW_WITH_WARNINGS,
        lambda s: clean_file(s, extra_claim=True),
    ),
    VerdictCase("thin file", VerdictCode.ESCALATE_TO_HUMAN, thin_file),
    VerdictCase("conflicting file, approve", VerdictCode.BLOCK, conflicting_file),
    VerdictCase("conflicting file, deny", VerdictCode.BLOCK, lambda s: deny(conflicting_file(s))),
)
