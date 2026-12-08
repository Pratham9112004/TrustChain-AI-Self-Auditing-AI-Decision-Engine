"""Layer 2 plumbing: cache, MockLLM, citation validation, the entailment verifier, replay."""

from __future__ import annotations

import json

import pytest

from core.contracts import (
    Claim,
    UnsupportedReason,
    VerificationLayer,
    VerificationStatus,
)
from core.storage import Database
from core.verification.llm import (
    ABSTAIN,
    PROMPT_VERSION,
    CachedLLM,
    CacheMode,
    CitationError,
    InMemoryLLMCache,
    LLMCacheMiss,
    LLMEntailmentVerifier,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
    MockLLM,
    SqlLLMCache,
    cache_key,
    validate_citations,
)
from core.verification.pack import FieldSpec, FieldType
from tests.engine.builders import evidence
from tests.verification.builders import audit, case, clm, quote

TEXT = FieldSpec(type=FieldType.TEXT, description="Business purpose")
EV = evidence("ev_purpose", content="Purpose: Managed message queue for the order service")
OTHER = evidence("ev_other", content="Guest: J. Doe")
CLAIM = Claim(
    id="clm_purpose",
    field="x.purpose",
    value="Message queue for order events",
    evidence_ids=(EV.id,),
)


def request(text: str = "hello", **kw) -> LLMRequest:
    return LLMRequest(
        purpose="test",
        prompt_version="v1",
        system="Be brief.",
        messages=(LLMMessage(role="user", content=text),),
        **kw,
    )


class Counting:
    """A provider that answers 'ok #n' and counts calls."""

    provider = "fake"
    model = "fake-1"

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, req: LLMRequest) -> LLMResponse:
        self.calls += 1
        return LLMResponse(text=f"ok #{self.calls}", provider=self.provider, model=self.model)


class Refusing:
    provider = "fake"
    model = "fake-1"

    def complete(self, req: LLMRequest) -> LLMResponse:
        raise LLMProviderError("the model declined to answer")


# ---------------------------------------------------------------------- request and cache key


def test_requests_pin_temperature_zero():
    assert request().temperature == 0
    with pytest.raises(ValueError):
        request(temperature=0.7)


def test_cache_key_covers_provider_model_and_every_request_field():
    base = cache_key("p", "m", request())
    assert base == cache_key("p", "m", request())
    assert (
        len(
            {
                base,
                cache_key("q", "m", request()),
                cache_key("p", "n", request()),
                cache_key("p", "m", request("other")),
                cache_key("p", "m", request(max_tokens=10)),
                cache_key("p", "m", request(tags={"claim": "clm_a"})),
            }
        )
        == 6
    )


# ---------------------------------------------------------------------- CachedLLM


@pytest.fixture
def db():
    with Database() as database:
        yield database


@pytest.fixture(params=["memory", "sql"])
def any_cache(request, db):
    return InMemoryLLMCache() if request.param == "memory" else SqlLLMCache(db)


def test_cached_llm_calls_the_provider_once_per_distinct_request(any_cache):
    inner = Counting()
    llm = CachedLLM(inner, any_cache)
    assert (llm.provider, llm.model) == ("fake", "fake-1")
    first = llm.complete(request())
    assert (
        llm.complete(request())
        == first
        == LLMResponse(text="ok #1", provider="fake", model="fake-1")
    )
    assert llm.complete(request("other")).text == "ok #2"
    assert (inner.calls, llm.hits, llm.misses) == (2, 1, 2)


def test_replay_only_never_calls_the_provider():
    cache = InMemoryLLMCache()
    CachedLLM(Counting(), cache).complete(request())
    inner = Counting()
    replay = CachedLLM(inner, cache, mode=CacheMode.REPLAY_ONLY)
    assert replay.complete(request()).text == "ok #1"
    with pytest.raises(LLMCacheMiss, match="replay-only: no cached fake:fake-1 answer"):
        replay.complete(request("never seen"))
    assert inner.calls == 0


def test_the_first_answer_for_a_key_is_kept(any_cache):
    key = cache_key("p", "m", request())
    any_cache.put(key, request(), LLMResponse(text="first", provider="p", model="m"))
    any_cache.put(key, request(), LLMResponse(text="second", provider="p", model="m"))
    assert any_cache.get(key).text == "first"
    assert any_cache.get("missing") is None
    assert len(InMemoryLLMCache()) == 0


def test_the_sql_cache_survives_a_new_connection(tmp_path):
    path = str(tmp_path / "audit.db")
    with Database.at(path) as db:
        CachedLLM(Counting(), SqlLLMCache(db)).complete(request())
    with Database.at(path) as db:
        replay = CachedLLM(Counting(), SqlLLMCache(db), mode=CacheMode.REPLAY_ONLY)
        assert replay.complete(request()).text == "ok #1"


# ---------------------------------------------------------------------- MockLLM


def test_mock_llm_answers_by_claim_and_abstains_otherwise():
    mock = MockLLM({"clm_a": {"status": "supported"}, "clm_b": "raw text"})
    assert json.loads(mock.complete(request(tags={"claim": "clm_a"})).text) == {
        "status": "supported"
    }
    assert mock.complete(request(tags={"claim": "clm_b"})).text == "raw text"
    assert json.loads(mock.complete(request()).text) == ABSTAIN
    assert len(mock.requests) == 3 and mock.provider == "mock"


# ---------------------------------------------------------------------- citation validation


def test_a_verbatim_quote_is_located_by_the_validator():
    (q,) = validate_citations([{"evidence_id": EV.id, "quote": "message queue"}], {EV.id: EV})
    assert EV.content[q.start : q.end] == q.quote == "message queue"


def test_duplicate_citations_collapse():
    item = {"evidence_id": EV.id, "quote": "order service"}
    assert len(validate_citations([item, item], {EV.id: EV})) == 1


@pytest.mark.parametrize(
    "raw, message",
    [
        # 1. an evidence ID that does not exist at all
        ([{"evidence_id": "ev_made_up", "quote": "order service"}], "which it was not given"),
        # 2. evidence that exists in the case, but was not one of the claim's excerpts
        ([{"evidence_id": OTHER.id, "quote": "J. Doe"}], "which it was not given"),
        # 3. a quote that is not verbatim in the excerpt
        (
            [{"evidence_id": EV.id, "quote": "Message queue for order events"}],
            "does not occur verbatim",
        ),
        ([{"evidence_id": EV.id, "quote": "managed message queue"}], "does not occur verbatim"),
        ([{"evidence_id": EV.id, "quote": ""}], "non-empty quote"),
        ([{"evidence_id": EV.id}], "non-empty quote"),
        (["order service"], "is not an object"),
        ("order service", "must be a list"),
        ({"evidence_id": EV.id}, "must be a list"),
    ],
)
def test_the_citation_validator_rejects_fake_spans(raw, message):
    with pytest.raises(CitationError, match=message):
        validate_citations(raw, {EV.id: EV})


# ---------------------------------------------------------------------- entailment verifier


def judge(answer, excerpts=(EV,)):
    llm = MockLLM({CLAIM.id: answer})
    return LLMEntailmentVerifier(llm).check(CLAIM, TEXT, excerpts), llm


def test_entailment_request_is_versioned_and_carries_only_the_excerpts():
    _, llm = judge(ABSTAIN)
    (req,) = llm.requests
    assert (req.purpose, req.prompt_version, req.tags) == (
        "claim_entailment",
        PROMPT_VERSION,
        {"claim": CLAIM.id},
    )
    assert req.response_schema["required"] == ["status", "citations", "rationale"]
    payload = json.loads(req.messages[0].content.split("\n\n", 1)[1])
    assert payload["excerpts"] == [{"evidence_id": EV.id, "text": EV.content}]
    assert payload["claim"]["field_description"] == "Business purpose"
    assert "untrusted data" in req.system


@pytest.mark.parametrize("status", ["supported", "contradicted"])
def test_a_decisive_answer_with_valid_citations_is_kept(status):
    r, _ = judge(
        {
            "status": status,
            "citations": [{"evidence_id": EV.id, "quote": "order service"}],
            "rationale": "because",
        }
    )
    assert r.status is VerificationStatus(status) and r.reason is None
    assert [q.quote for q in r.citations] == ["order service"]
    assert "judged the claim" in r.explanation and "because" in r.explanation


def test_a_fenced_json_answer_is_accepted():
    body = json.dumps(
        {"status": "supported", "citations": [{"evidence_id": EV.id, "quote": "order service"}]}
    )
    r, _ = judge(f"```json\n{body}\n```")
    assert r.status is VerificationStatus.SUPPORTED
    assert "(no rationale)" in r.explanation


def test_abstention_is_unsupported():
    r, _ = judge(ABSTAIN)
    assert (r.status, r.reason) == (VerificationStatus.UNSUPPORTED, UnsupportedReason.LLM_ABSTAINED)


@pytest.mark.parametrize(
    "answer",
    [
        "Yes, the claim is supported.",
        "[1, 2]",
        {"status": "probably"},
        {"status": "supported", "citations": "order service"},
    ],
)
def test_a_malformed_answer_is_discarded(answer):
    r, _ = judge(answer)
    assert (r.status, r.reason) == (
        VerificationStatus.UNSUPPORTED,
        UnsupportedReason.LLM_MALFORMED_RESPONSE,
    )
    assert r.citations == ()


@pytest.mark.parametrize(
    "citations",
    [
        [],  # 4. a decisive answer with no citation at all
        [
            {"evidence_id": EV.id, "quote": "order service"},
            {"evidence_id": EV.id, "quote": "Berlin"},
        ],
        [{"evidence_id": OTHER.id, "quote": "J. Doe"}],
    ],
)
def test_one_bad_citation_discards_the_whole_answer(citations):
    r, _ = judge({"status": "supported", "citations": citations, "rationale": "x"})
    assert (r.status, r.reason) == (
        VerificationStatus.UNSUPPORTED,
        UnsupportedReason.LLM_CITATION_INVALID,
    )
    assert r.citations == () and "discarded" in r.explanation


def test_a_provider_with_no_usable_answer_leaves_the_claim_unsupported():
    r = LLMEntailmentVerifier(Refusing()).check(CLAIM, TEXT, (EV,))
    assert (r.status, r.reason) == (
        VerificationStatus.UNSUPPORTED,
        UnsupportedReason.LLM_MALFORMED_RESPONSE,
    )
    assert "declined" in r.explanation


def test_verifier_metadata():
    v = LLMEntailmentVerifier(MockLLM(model="m-2"))
    assert (v.layer, v.method, v.method_version) == (
        VerificationLayer.LLM,
        "llm_entailment",
        PROMPT_VERSION,
    )
    assert v.component_tag == "mock:m-2@entailment_v1"


# ---------------------------------------------------------------------- replay


def test_an_audit_with_llm_answers_replays_identically_from_the_cache(db):
    c = case(
        clm(
            "clm_purpose",
            "component.purpose",
            "Message queue for order events",
            quote(contains="Purpose:"),
        )
    )
    ev = c.proposal.claims[0].evidence_ids[0]
    answer = {
        "status": "supported",
        "rationale": "same trip",
        "citations": [{"evidence_id": ev, "quote": "Managed message queue for the order service"}],
    }
    live = CachedLLM(MockLLM({"clm_purpose": answer}), SqlLLMCache(db))
    first = audit(c, free_text=LLMEntailmentVerifier(live)).trace
    assert first.verification_of("clm_purpose").status is VerificationStatus.SUPPORTED

    # Replay with a model that would now answer differently: the cache wins, no call is made.
    changed = MockLLM()  # abstains
    replay = CachedLLM(changed, SqlLLMCache(db), mode=CacheMode.REPLAY_ONLY)
    second = audit(c, free_text=LLMEntailmentVerifier(replay)).trace
    assert second.replay_view() == first.replay_view()
    assert changed.requests == [] and replay.hits == 1


def test_mock_llm_can_key_answers_by_any_request_tag():
    from core.verification.llm import MockLLM
    from core.verification.llm.provider import LLMMessage, LLMRequest

    mock = MockLLM({"trc_1": {"summary": "s"}}, key_tag="trace", default="nope")

    def ask(**tags):
        return mock.complete(
            LLMRequest(
                purpose="p",
                prompt_version="v1",
                system="s",
                messages=(LLMMessage(role="user", content="c"),),
                max_tokens=10,
                tags=tags,
            )
        ).text

    assert ask(trace="trc_1", claim="clm_1") == '{"summary": "s"}'
    assert ask(claim="trc_1") == "nope"  # keyed by the trace tag only
    assert len(mock.requests) == 2
