"""Quote claims and self-reported sources (ADR-052).

A quote claim says "the cited evidence contains this text". Code settles it alone: the
text is there (SUPPORTED, with the exact spans) or it is not (UNSUPPORTED
``quote_not_found``); the LLM is never asked. Evidence from a self-reported source type
(text only the agent vouches for) can never make a claim SUPPORTED on its own.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from core.contracts import (
    Claim,
    DecisionProposal,
    Rationale,
    Task,
    UnsupportedReason,
    VerificationLayer,
    VerificationStatus,
)
from core.engine import InMemoryEvidenceStore, default_pipeline
from core.verification.llm import LLMEntailmentVerifier, MockLLM
from core.verification.matching import compare, find_quote
from core.verification.pack import (
    FieldSpec,
    FieldType,
    PackError,
    PackRegistry,
    VerificationPack,
)
from plugins.adapters import TextDocumentAdapter

NOW = datetime(2026, 12, 8, tzinfo=UTC)
S = VerificationStatus
R = UnsupportedReason

PACK = {
    "pack": "q",
    "task_kinds": ["decide"],
    "fields": {
        "cited.quote": {"type": "quote"},
        "claim.statement": {"type": "text"},
        "app.port": {"type": "number"},
    },
    "self_reported_source_types": ["agent.*"],
}

REQUIREMENTS = (
    "Project requirements\n"
    "The service MUST work offline for up to 7 days.\n"
    "Data is stored in “one” region — eu-west.\n"
    "Port: 8080\n"
)


def _ingest(store, text, source_type):
    adapter = TextDocumentAdapter()
    record = adapter.record(text, source_type=source_type, case_id="D-1", received_at=NOW)
    ext = adapter.extract(record, extracted_at=NOW)
    store.ingest(ext)
    return ext


def run(claims, *, sources=(("project.requirements", REQUIREMENTS),), pack=PACK, free_text=None):
    """Audit ``claims``; each cites the evidence whose content contains its ``cite`` text."""
    store = InMemoryEvidenceStore()
    exts = [_ingest(store, text, stype) for stype, text in sources]
    built, refs = [], []
    for i, (field, value, cite) in enumerate(claims):
        ev = next(e for x in exts for e in x.evidence if cite in e.content)
        refs.append(ev.id)
        built.append(Claim(id=f"clm_{i}", field=field, value=value, evidence_ids=(ev.id,)))
    proposal = DecisionProposal(
        id="prop_q",
        agent_id="agent",
        agent_version="1",
        task=Task(kind="decide", case_id="D-1"),
        proposed_decision="approve",
        claims=tuple(built),
        evidence_refs=tuple(dict.fromkeys(refs)),
        rationale=Rationale(text="Because."),
        submitted_at=NOW,
    )
    packs = PackRegistry([VerificationPack.model_validate(pack)])
    result = default_pipeline(store, packs=packs, free_text=free_text).audit(proposal)
    return {v.claim_id: v for v in result.trace.verifications}, result


def test_a_verbatim_quote_is_supported_with_its_exact_span():
    vs, result = run([("cited.quote", "the service must work offline", "MUST work offline")])
    v = vs["clm_0"]
    assert (v.status, v.method, v.layer) == (
        S.SUPPORTED,
        "verbatim_quote",
        VerificationLayer.DETERMINISTIC,
    )
    (q,) = v.citations
    assert (
        q.quote == "The service MUST work offline"
    )  # the evidence's own text, re-read by the trace
    assert result.verdict == "allow"


def test_typographic_marks_and_an_ellipsis_do_not_hide_a_real_quote():
    vs, _ = run([("cited.quote", 'stored in "one" region - eu-west', "region")])
    assert vs["clm_0"].status is S.SUPPORTED
    vs, _ = run([("cited.quote", "The service ... for up to 7 days", "offline")])
    v = vs["clm_0"]
    assert v.status is S.SUPPORTED
    assert [q.quote for q in v.citations] == ["The service", "for up to 7 days"]


@pytest.mark.parametrize(
    "quote",
    [
        "The service MAY work offline",  # one word changed
        "work offline for up to 30 days",  # a number changed
        "offline service",  # words reordered
        "7 days ... The service",  # fragments out of order
    ],
)
def test_a_misquote_is_quote_not_found_and_never_reaches_the_llm(quote):
    llm = MockLLM(default={"status": "supported", "citations": [], "rationale": "trust me"})
    vs, _ = run([("cited.quote", quote, "offline")], free_text=LLMEntailmentVerifier(llm))
    v = vs["clm_0"]
    assert (v.status, v.reason, v.method) == (S.UNSUPPORTED, R.QUOTE_NOT_FOUND, "verbatim_quote")
    assert v.layer is VerificationLayer.DETERMINISTIC
    assert llm.requests == []  # code settled it; the model was not consulted


def test_a_quote_ignores_the_field_map_of_the_excerpt_it_cites():
    """A mapped line ('Port: 8080' reads app.port) can still be quoted verbatim."""
    pack = {
        **PACK,
        "sources": {
            "project.requirements": {
                "text": [{"field": "app.port", "pattern": r"^Port:\s*(?P<value>\d+)$"}]
            }
        },
    }
    vs, _ = run([("cited.quote", "Port: 8080", "Port")], pack=pack)
    assert vs["clm_0"].status is S.SUPPORTED


def test_self_reported_evidence_alone_never_supports_a_claim():
    vs, result = run(
        [("cited.quote", "Postgres 17 supports this", "Postgres")],
        sources=(("agent.url", "Release notes: Postgres 17 supports this feature.\n"),),
    )
    v = vs["clm_0"]
    assert (v.status, v.reason, v.method) == (
        S.UNSUPPORTED,
        R.SELF_REPORTED_ONLY,
        "self_report_check",
    )
    assert "agent.url" in v.explanation and "contains the quoted text" in v.explanation
    # with no claim established, claim support (and so confidence) is zero: a person decides
    assert result.verdict == "escalate_to_human"
    assert [b.code.value for b in result.trace.verdict.blockers] == ["low_confidence"]


def test_self_reported_evidence_still_counts_next_to_a_re_read_source():
    vs, _ = run(
        [("app.port", 8080, "Port"), ("cited.quote", "port 8080 is free", "free")],
        sources=(("project.requirements", REQUIREMENTS), ("agent.command", "port 8080 is free\n")),
    )
    assert vs["clm_0"].status is S.SUPPORTED  # project file
    assert vs["clm_1"].reason is R.SELF_REPORTED_ONLY  # only the pasted command output


def test_a_self_reported_contradiction_still_counts():
    """Self-reported text cannot vouch for a claim, but the agent's own paste disagreeing
    with it is still a finding."""
    vs, _ = run(
        [("app.port", 9090, "Port")],
        sources=(("agent.command", "Port: 8080\n"),),
    )
    assert vs["clm_0"].status is S.CONTRADICTED


def test_without_a_pack_nothing_is_self_reported():
    pack = {k: v for k, v in PACK.items() if k != "self_reported_source_types"}
    vs, _ = run(
        [("cited.quote", "supports this", "Postgres")],
        sources=(("agent.url", "Postgres 17 supports this.\n"),),
        pack=pack,
    )
    assert vs["clm_0"].status is S.SUPPORTED


# ---------------------------------------------------------------------- units


def test_find_quote_returns_spans_in_the_original_text():
    text = "A “quoted” word — and more."
    spans = find_quote(text, '"quoted" word - and')
    assert spans is not None
    assert [text[a:b] for a, b in spans] == ["“quoted” word — and"]
    assert find_quote(text, "...") is None  # nothing but an ellipsis quotes nothing
    assert find_quote(text, "quote") is None  # whole words only


def test_pack_patterns_for_self_reported_types():
    pack = VerificationPack.model_validate(PACK)
    assert pack.is_self_reported("agent.url") and not pack.is_self_reported("project.file")
    assert pack.all_self_reported(["agent.url", "agent.user"])
    assert not pack.all_self_reported(["agent.url", "project.file"])
    assert not pack.all_self_reported([])


def test_quote_fields_cannot_be_mapped_or_material():
    with pytest.raises(PackError, match="cannot be read through a field map"):
        VerificationPack.from_mapping(
            {
                **PACK,
                "sources": {"x": {"text": [{"field": "cited.quote", "pattern": "(?P<value>.+)"}]}},
            }
        )
    with pytest.raises(ValueError, match="cannot be material"):
        FieldSpec(type=FieldType.QUOTE, material="always")


def test_code_never_compares_quotes_as_values():
    cmp = compare("a", "a", FieldSpec(type=FieldType.QUOTE))
    assert cmp.agreement.value == "undecided"
