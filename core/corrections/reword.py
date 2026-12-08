"""Optional LLM rewording of corrections, validated against the findings (ADR-056).

Template instructions are precise but stiff. An LLM may rewrite each one for the agent,
but code keeps control of what a correction *is*:

- the model sees each correction's ID, instruction and the finding behind it, and
  answers ``{"corrections": [{"id": "cor_...", "text": "..."}]}``;
- a rewording is kept only if its ID is one of the corrections given and its text is
  non-empty (and not too long); anything else is dropped, and that correction keeps its
  template wording. A rewording can't add, remove or retarget a correction.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from core.contracts.corrections import Correction
from core.verification.llm.provider import LLMMessage, LLMProvider, LLMProviderError, LLMRequest

PROMPT_VERSION = "reword_v1"
MAX_TEXT = 1200

SYSTEM_PROMPT = """\
You rewrite audit corrections for an AI coding agent so they are clear and actionable.
Each correction answers one finding of an automated audit. Keep every fact, ID, file \
path and quoted text exactly; do not add requirements or soften must-fix items. One \
or two sentences each. Answer with a single JSON object: \
{"corrections": [{"id": "<the correction id>", "text": "<rewritten instruction>"}]}."""

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "corrections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "text": {"type": "string"}},
                "required": ["id", "text"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["corrections"],
    "additionalProperties": False,
}

_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


@dataclass(frozen=True)
class Reworded:
    corrections: tuple[Correction, ...]
    kept: int
    dropped: tuple[str, ...]


def reword_corrections(
    corrections: tuple[Correction, ...], llm: LLMProvider, *, trace_id: str
) -> Reworded:
    """The same corrections, with validated rewordings applied (see the module docstring)."""
    if not corrections:
        return Reworded((), 0, ())
    payload = [
        {
            "id": c.id,
            "severity": c.severity.value,
            "instruction": c.instruction,
            "finding": c.detail,
        }
        for c in corrections
    ]
    request = LLMRequest(
        purpose="correction_rewording",
        prompt_version=PROMPT_VERSION,
        system=SYSTEM_PROMPT,
        messages=(LLMMessage(role="user", content=json.dumps(payload, ensure_ascii=False)),),
        max_tokens=4000,
        response_schema=RESPONSE_SCHEMA,
        tags={"trace": trace_id},
    )
    try:
        text = llm.complete(request).text.strip()
    except LLMProviderError as exc:
        return Reworded(corrections, 0, (f"no usable answer: {exc}",))
    if m := _FENCE.match(text):
        text = m[1]
    try:
        items = json.loads(text)["corrections"]
        assert isinstance(items, list)
    except (ValueError, KeyError, TypeError, AssertionError):
        return Reworded(corrections, 0, ("the answer was not the expected JSON",))
    by_id = {c.id: c for c in corrections}
    new: dict[str, str] = {}
    dropped: list[str] = []
    for i, item in enumerate(items, start=1):
        cid = item.get("id") if isinstance(item, dict) else None
        body = item.get("text") if isinstance(item, dict) else None
        if cid not in by_id:
            dropped.append(f"#{i}: answers no correction ({cid!r})")
        elif not isinstance(body, str) or not body.strip() or len(body) > MAX_TEXT:
            dropped.append(f"#{i}: empty or too long")
        elif cid in new:
            dropped.append(f"#{i}: {cid} reworded twice")
        else:
            new[cid] = " ".join(body.split())
    wording = re.sub(r"[^a-z0-9_.:-]", "-", f"llm:{llm.provider}:{llm.model}".lower())[:64]
    out = tuple(
        c.model_copy(update={"instruction": new[c.id], "wording": wording}) if c.id in new else c
        for c in corrections
    )
    return Reworded(out, len(new), tuple(dropped))
