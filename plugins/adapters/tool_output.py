"""ToolOutputAdapter: the JSON output of a tool an agent called, as evidence.

The source type is ``tool.<tool name>``, so reliability is tracked per tool. An agent's
``ToolCall.result_source_ids`` can then point at the source this adapter produces, and
``ToolCall.output_hash`` should equal that source's ``content_hash``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from core.evidence import RawRecord
from plugins.adapters._structured import StructuredAdapter


class ToolOutputAdapter(StructuredAdapter):
    name = "tool-output"
    version = "0.1.0"

    def __init__(self, tool_name: str) -> None:
        self.tool_name = tool_name
        self.source_type = f"tool.{tool_name}"

    def expected_source_type(self) -> str:
        return self.source_type

    def locator_prefix(self, document: Any) -> str:
        return f"tool={self.tool_name};"

    def record(
        self,
        output: Any,
        *,
        case_id: str | None,
        received_at: datetime,
        issuer: str | None = None,
        uri: str | None = None,
    ) -> RawRecord:
        """Wrap a tool's (already obtained) JSON output as a raw record."""
        return RawRecord.from_json(
            output,
            source_type=self.source_type,
            case_id=case_id,
            issuer=issuer or self.tool_name,
            received_at=received_at,
            uri=uri,
        )
