"""TrustChain for a project: the product layer over the auditor core.

It turns an agent's decision into an audit (``collect``), applies the project's policy
(``config``), keeps the per-project state in ``.trustchain/`` (``service``), writes the
readable records (``records``) and serves it all over MCP (``mcp_server``). It may
import ``core`` and ``plugins``; the core never imports it.
"""
