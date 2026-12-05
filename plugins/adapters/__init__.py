"""Format adapters: raw documents, tool outputs, DB rows, API responses -> Sources/Evidence.

Each implements ``core.evidence.EvidenceAdapter``. They know formats, not domains;
domain-specific parsers (e.g. a paystub field extractor) would sit next to them.
"""

from __future__ import annotations

from plugins.adapters.api_response import ApiResponseAdapter
from plugins.adapters.db_row import DbRowAdapter
from plugins.adapters.text_document import TextDocumentAdapter
from plugins.adapters.tool_output import ToolOutputAdapter

__all__ = ["ApiResponseAdapter", "DbRowAdapter", "TextDocumentAdapter", "ToolOutputAdapter"]
