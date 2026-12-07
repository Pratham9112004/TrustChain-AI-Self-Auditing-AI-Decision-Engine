"""Code-review case files: a pull request's raw records as sources and evidence.

=====================  ===================================  ========================
record                 format adapter                       source type
=====================  ===================================  ========================
pull request metadata  ``ApiResponseAdapter``               ``api.code_host``
CI test run            ``ToolOutputAdapter("ci.tests")``    ``tool.ci.tests``
static-analysis scan   ``ToolOutputAdapter(...)``           ``tool.static_analysis``
author's description   ``TextDocumentAdapter``              ``pr_description``
=====================  ===================================  ========================

The verification pack (``plugins/verification_packs/code_review.yaml``) says which field
each excerpt holds.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from core.evidence import Extraction
from plugins.adapters.api_response import ApiResponseAdapter
from plugins.adapters.text_document import TextDocumentAdapter
from plugins.adapters.tool_output import ToolOutputAdapter

PULL_URL = "https://code.example.com/api/v3/pulls/{number}"


class CodeReviewCaseAdapter:
    name = "code-review-case"
    version = "1.0.0"

    def __init__(self) -> None:
        self._host = ApiResponseAdapter("api.code_host")
        self._ci = ToolOutputAdapter("ci.tests")
        self._scan = ToolOutputAdapter("static_analysis")
        self._text = TextDocumentAdapter()

    def extract(
        self,
        *,
        case_id: str,
        received_at: datetime,
        pull_request: Mapping[str, Any],
        ci_run: Mapping[str, Any],
        scan: Mapping[str, Any],
        description: str,
    ) -> tuple[Extraction, ...]:
        """PR metadata body, CI tool output, scanner tool output, description text."""
        at = {"case_id": case_id, "received_at": received_at}
        records = (
            (
                self._host,
                self._host.record(
                    method="GET",
                    url=PULL_URL.format(number=pull_request.get("number", "unknown")),
                    status=200,
                    body=dict(pull_request),
                    **at,
                ),
            ),
            (self._ci, self._ci.record(dict(ci_run), **at)),
            (self._scan, self._scan.record(dict(scan), **at)),
            (self._text, self._text.record(description, source_type="pr_description", **at)),
        )
        return tuple(a.extract(r, extracted_at=received_at) for a, r in records)
