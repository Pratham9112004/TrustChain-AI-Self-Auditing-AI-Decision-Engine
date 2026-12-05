"""Layer 2: an LLM verifier for free-text claims, behind a vendor-neutral interface (ADR-022).

- ``LLMProvider``: anything that answers an ``LLMRequest``. The Anthropic
  implementation lives in ``plugins/llm`` so the core never imports a vendor SDK.
- ``CachedLLM``: every answer is cached by a hash of provider, model, prompt version and
  request, so replays are exact (principle 6); ``replay_only`` refuses to call out.
- ``MockLLM``: scripted answers for tests; abstains unless told otherwise.
- ``LLMEntailmentVerifier``: the free-text verifier. Its citations are validated against
  the excerpts it was given; one bad citation discards the whole answer.
"""

from __future__ import annotations

from core.verification.llm.cache import (
    CachedLLM,
    CacheMode,
    InMemoryLLMCache,
    LLMCache,
    LLMCacheMiss,
    SqlLLMCache,
    cache_key,
)
from core.verification.llm.citations import CitationError, validate_citations
from core.verification.llm.entailment import PROMPT_VERSION, LLMEntailmentVerifier
from core.verification.llm.mock import ABSTAIN, MockLLM
from core.verification.llm.provider import (
    LLMMessage,
    LLMProvider,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
)

__all__ = [
    "ABSTAIN",
    "PROMPT_VERSION",
    "CacheMode",
    "CachedLLM",
    "CitationError",
    "InMemoryLLMCache",
    "LLMCache",
    "LLMCacheMiss",
    "LLMEntailmentVerifier",
    "LLMMessage",
    "LLMProvider",
    "LLMProviderError",
    "LLMRequest",
    "LLMResponse",
    "MockLLM",
    "SqlLLMCache",
    "cache_key",
    "validate_citations",
]
