"""MockLLM: scripted answers keyed by the claim being checked. For tests and keyless runs.

By default it abstains, which is the honest stand-in for "no model available": the claim
stays UNSUPPORTED (``llm_abstained``), and nothing is invented.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from core.verification.llm.provider import LLMRequest, LLMResponse

ABSTAIN: dict[str, Any] = {
    "status": "not_enough_info",
    "citations": [],
    "rationale": "MockLLM abstains: no model was consulted.",
}


class MockLLM:
    provider = "mock"

    def __init__(
        self,
        answers: Mapping[str, str | Mapping[str, Any]] | None = None,
        *,
        default: str | Mapping[str, Any] = ABSTAIN,
        model: str = "mock-llm-1",
    ) -> None:
        """``answers`` maps a claim ID (request tag 'claim') to a JSON object or raw text."""
        self.answers = dict(answers or {})
        self.default = default
        self.model = model
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        answer = self.answers.get(request.tags.get("claim", ""), self.default)
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        return LLMResponse(text=text, provider=self.provider, model=self.model)
