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
        key_tag: str = "claim",
    ) -> None:
        """``answers`` maps the value of the request tag ``key_tag`` (by default the claim
        ID; 'trace' or 'proposal' for summaries) to a JSON object or raw text."""
        self.answers = dict(answers or {})
        self.key_tag = key_tag
        self.default = default
        self.model = model
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        answer = self.answers.get(request.tags.get(self.key_tag, ""), self.default)
        text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        return LLMResponse(text=text, provider=self.provider, model=self.model)
