"""The lexical baseline: a labelled lower bound for free text, never the default."""

from __future__ import annotations

from core.contracts import Claim, UnsupportedReason, VerificationLayer, VerificationStatus
from core.verification.baseline import LexicalBaseline
from core.verification.pack import FieldSpec, FieldType
from tests.engine.builders import evidence

TEXT = FieldSpec(type=FieldType.TEXT)
B = LexicalBaseline()


def check(value: str, *contents: str):
    excerpts = tuple(evidence(f"ev_{i}", content=c) for i, c in enumerate(contents))
    return B.check(Claim(id="clm_p", field="x.purpose", value=value), TEXT, excerpts)


def test_word_overlap_supports_and_quotes_the_best_line():
    r = check(
        "Message queue for the order service",
        "Quote\n\nPurpose: Managed message queue for the order service\n",
    )
    assert r.status is VerificationStatus.SUPPORTED
    (q,) = r.citations
    assert q.quote == "Purpose: Managed message queue for the order service"
    assert "100% word overlap" in r.explanation


def test_a_negated_line_contradicts():
    r = check("Applicant employed full time", "Applicant is not employed full time.")
    assert r.status is VerificationStatus.CONTRADICTED
    assert r.explanation.endswith("which is negated.")
    both = check("Applicant not employed", "Applicant was not employed.")
    assert both.status is VerificationStatus.SUPPORTED  # both negated: no contradiction


def test_too_little_overlap_abstains():
    r = check("Client dinner in Munich", "Purpose: Managed message queue for the order service")
    assert (r.status, r.reason) == (
        VerificationStatus.UNSUPPORTED,
        UnsupportedReason.CITATION_SILENT,
    )
    assert r.citations == ()
    assert check("the and of", "the and of").status is VerificationStatus.UNSUPPORTED  # no words


def test_known_blind_spot_antonyms_look_like_support():
    r = check("Part-time contractor", "Full-time contractor since 2021")
    assert r.status is VerificationStatus.SUPPORTED  # wrong, and documented as such


def test_it_is_labelled_as_a_deterministic_heuristic():
    assert B.layer is VerificationLayer.DETERMINISTIC
    assert (B.method, B.component_tag) == ("lexical_baseline", None)
