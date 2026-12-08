"""Format adapters: raw documents, tool outputs, DB rows, API responses -> Sources/Evidence.

Each implements ``core.evidence.EvidenceAdapter``. They know formats, not domains;
parsers for one kind of record (e.g. a field extractor for a vendor quote) would sit
next to them.
"""

from __future__ import annotations

from plugins.adapters.api_response import ApiResponseAdapter
from plugins.adapters.db_row import DbRowAdapter
from plugins.adapters.json_document import JsonDocumentAdapter
from plugins.adapters.text_document import TextDocumentAdapter
from plugins.adapters.text_excerpt import TextExcerptAdapter, line_bounds, trimmed
from plugins.adapters.tool_output import ToolOutputAdapter

__all__ = [
    "ApiResponseAdapter",
    "DbRowAdapter",
    "JsonDocumentAdapter",
    "TextDocumentAdapter",
    "TextExcerptAdapter",
    "ToolOutputAdapter",
    "line_bounds",
    "trimmed",
]
