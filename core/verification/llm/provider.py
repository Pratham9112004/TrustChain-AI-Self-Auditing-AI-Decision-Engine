"""The vendor-neutral LLM interface. Requests are immutable and hashable for the cache."""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import Field

from core.contracts.common import Contract, Slug, Version


class LLMMessage(Contract):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class LLMRequest(Contract):
    """One LLM call, as the cache keys it.

    ``temperature`` records the intent (principle 6). A provider whose API rejects
    sampling parameters may leave it out of the wire request; replay then rests on the
    cache (``CachedLLM``), which is what makes an audit reproducible either way.
    """

    purpose: Slug = Field(description="What the call is for, e.g. 'claim_entailment'.")
    prompt_version: Version
    system: str = Field(min_length=1)
    messages: tuple[LLMMessage, ...] = Field(min_length=1)
    max_tokens: int = Field(default=1024, ge=1, le=64000)
    temperature: Literal[0] = 0
    response_schema: dict[str, Any] | None = Field(
        default=None, description="JSON Schema the answer must follow, if the provider can."
    )
    tags: dict[str, str] = Field(
        default_factory=dict, description="Labels for tracing and mocks, e.g. the claim ID."
    )


class LLMResponse(Contract):
    text: str = Field(min_length=1)
    provider: Slug
    model: str = Field(min_length=1)


class LLMProviderError(RuntimeError):
    """The provider answered, but with nothing usable (a refusal, a truncated answer).

    Transport and authentication failures are not this: they propagate and fail the audit.
    """


class LLMProvider(Protocol):
    #: Short provider name, e.g. 'anthropic' or 'mock'.
    provider: str
    #: Exact model ID the answers come from.
    model: str

    def complete(self, request: LLMRequest) -> LLMResponse: ...
