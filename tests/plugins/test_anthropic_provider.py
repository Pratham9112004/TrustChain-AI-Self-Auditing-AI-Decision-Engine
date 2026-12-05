"""AnthropicProvider, against a fake client shaped like the SDK's (no network, no key)."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from core.contracts import Claim, VerificationStatus
from core.verification.llm import (
    CachedLLM,
    LLMEntailmentVerifier,
    LLMMessage,
    LLMProviderError,
    LLMRequest,
)
from core.verification.pack import FieldSpec, FieldType
from plugins.llm import anthropic as provider_module
from plugins.llm.anthropic import DEFAULT_MODEL, AnthropicProvider
from tests.engine.builders import evidence


def message(*blocks, stop="end_turn", model=DEFAULT_MODEL, details=None):
    return SimpleNamespace(
        content=list(blocks), stop_reason=stop, model=model, stop_details=details
    )


def text(t: str):
    return SimpleNamespace(type="text", text=t)


class FakeClient:
    def __init__(self, reply):
        self.calls: list[dict] = []
        self.messages = SimpleNamespace(create=self._create)
        self._reply = reply

    def _create(self, **params):
        self.calls.append(params)
        return self._reply


def request(**kw) -> LLMRequest:
    return LLMRequest(
        purpose="claim_entailment",
        prompt_version="entailment_v1",
        system="sys",
        messages=(LLMMessage(role="user", content="check"),),
        **kw,
    )


def test_the_request_maps_onto_the_messages_api():
    client = FakeClient(message(text('{"ok": true}')))
    p = AnthropicProvider(client=client)
    r = p.complete(request(max_tokens=2000, response_schema={"type": "object"}))
    (params,) = client.calls
    assert params == {
        "model": "claude-sonnet-5-5",
        "max_tokens": 2000,
        "system": "sys",
        "messages": [{"role": "user", "content": "check"}],
        "output_config": {"format": {"type": "json_schema", "schema": {"type": "object"}}},
    }
    assert "temperature" not in params  # current models reject sampling parameters
    assert (r.text, r.provider, r.model) == ('{"ok": true}', "anthropic", "claude-sonnet-5-5")


def test_effort_and_model_are_configurable():
    client = FakeClient(message(text("x")))
    AnthropicProvider("claude-opus-5-5", effort="low", client=client).complete(request())
    (params,) = client.calls
    assert params["model"] == "claude-opus-5-5"
    assert params["output_config"] == {"effort": "low"}


def test_no_output_config_without_schema_or_effort():
    client = FakeClient(message(text("x")))
    AnthropicProvider(client=client).complete(request())
    assert "output_config" not in client.calls[0]


def test_only_text_blocks_make_the_answer():
    thinking = SimpleNamespace(type="thinking", thinking="")
    reply = message(thinking, text('{"a":'), text(" 1}"))
    assert AnthropicProvider(client=FakeClient(reply)).complete(request()).text == '{"a": 1}'


def test_the_answering_model_is_recorded():
    reply = message(text("x"), model="claude-sonnet-5-5-served")
    assert AnthropicProvider(client=FakeClient(reply)).complete(request()).model == (
        "claude-sonnet-5-5-served"
    )


@pytest.mark.parametrize(
    "reply, message_part",
    [
        (message(stop="refusal", details=SimpleNamespace(category="cyber")), "declined"),
        (message(text('{"status": "sup'), stop="max_tokens"), "cut off at max_tokens=1024"),
        (message(text("   ")), "held no text"),
        (message(), "held no text"),
    ],
)
def test_unusable_answers_raise_provider_errors(reply, message_part):
    with pytest.raises(LLMProviderError, match=message_part):
        AnthropicProvider(client=FakeClient(reply)).complete(request())


def test_it_plugs_into_the_entailment_verifier_through_the_cache():
    ev = evidence("ev_p", content="Purpose: Quarterly team offsite, Hamburg")
    answer = {
        "status": "supported",
        "citations": [{"evidence_id": "ev_p", "quote": "team offsite, Hamburg"}],
        "rationale": "same",
    }
    client = FakeClient(message(text(json.dumps(answer))))
    verifier = LLMEntailmentVerifier(CachedLLM(AnthropicProvider(client=client)))
    claim = Claim(id="clm_p", field="x.purpose", value="Team offsite", evidence_ids=("ev_p",))
    spec = FieldSpec(type=FieldType.TEXT)
    for _ in range(2):
        r = verifier.check(claim, spec, (ev,))
        assert r.status is VerificationStatus.SUPPORTED
    assert len(client.calls) == 1  # the second check came from the cache
    assert verifier.component_tag == "anthropic:claude-sonnet-5-5@entailment_v1"
    assert client.calls[0]["max_tokens"] == 16000


def test_without_a_client_it_builds_the_sdk_client(monkeypatch):
    made = []
    fake_sdk = SimpleNamespace(Anthropic=lambda: made.append("client") or "sdk-client")
    monkeypatch.setitem(sys.modules, "anthropic", fake_sdk)
    p = AnthropicProvider()
    assert made == ["client"] and p._client == "sdk-client"
    assert p.model == provider_module.DEFAULT_MODEL
