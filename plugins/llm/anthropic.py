"""``AnthropicProvider``: the Claude Messages API behind the core's ``LLMProvider`` protocol.

Optional: install with ``uv sync --extra llm`` (or ``pip install trustchain[llm]``). The
``anthropic`` package is imported only when a provider is built without a client, so the
rest of the system, and every test, runs without it.

Credentials are resolved by the SDK, in its usual order (``ANTHROPIC_API_KEY``, then an
``ant auth login`` profile, ...); nothing here reads or stores a key.

Choices, and why:

- **No ``temperature``.** Current models reject non-default sampling parameters, so the
  request's ``temperature=0`` stays an intent recorded in the cache key. Replays are exact
  because ``CachedLLM`` serves the stored answer, not because sampling is greedy.
- **Structured output** (``output_config.format`` with the request's JSON Schema), so the
  answer is JSON. The verifier still parses and validates it: a schema guarantee is not
  a reason to trust the content.
- **No server-side model fallback on refusals.** The model that answers is part of the
  audit's component versions and of the cache key; a silent switch to another model would
  record an answer under the wrong name. A refusal becomes ``LLMProviderError`` and the
  claim stays UNSUPPORTED.
"""

from __future__ import annotations

from typing import Any

from core.verification.llm.provider import LLMProviderError, LLMRequest, LLMResponse

DEFAULT_MODEL = "claude-sonnet-5-5"


def _default_client() -> Any:
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise RuntimeError(
            "AnthropicProvider needs the 'anthropic' package: install the optional extra "
            "with `uv sync --extra llm` (or `pip install trustchain[llm]`)."
        ) from exc
    return anthropic.Anthropic()


class AnthropicProvider:
    provider = "anthropic"

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        effort: str | None = None,
        client: Any | None = None,
    ) -> None:
        """``client`` is injectable for tests; by default an ``anthropic.Anthropic()``.

        ``effort`` (low | medium | high | xhigh | max) is sent as ``output_config.effort``
        when given; otherwise the model's default applies.
        """
        self.model = model
        self.effort = effort
        self._client = client if client is not None else _default_client()

    def build_params(self, request: LLMRequest) -> dict[str, Any]:
        """The keyword arguments for ``client.messages.create``."""
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": request.max_tokens,
            "system": request.system,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        }
        output_config: dict[str, Any] = {}
        if request.response_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": request.response_schema}
        if self.effort is not None:
            output_config["effort"] = self.effort
        if output_config:
            params["output_config"] = output_config
        return params

    def complete(self, request: LLMRequest) -> LLMResponse:
        message = self._client.messages.create(**self.build_params(request))
        stop = getattr(message, "stop_reason", None)
        if stop == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None)
            raise LLMProviderError(f"the model declined to answer (category: {category})")
        if stop == "max_tokens":
            raise LLMProviderError(f"the answer was cut off at max_tokens={request.max_tokens}")
        text = "".join(
            block.text for block in message.content if getattr(block, "type", None) == "text"
        )
        if not text.strip():
            raise LLMProviderError(f"the response held no text (stop_reason: {stop})")
        return LLMResponse(
            text=text, provider=self.provider, model=getattr(message, "model", self.model)
        )
