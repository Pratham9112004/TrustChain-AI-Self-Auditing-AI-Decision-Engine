"""The Claude Code side of TrustChain: hooks that gate, capture and catch decisions.

- ``gate``: which tool calls need an audit at all, decided in milliseconds from the
  project's action rules (ADR-063);
- ``detect``: decisions the agent made without submitting them (ADR-068);
- ``hooks``: the hook handlers and the ``trustchain-hook`` entry point.

The plug-in's manifest (``.claude-plugin/plugin.json``) and ``hooks/hooks.json`` run
``trustchain-hook <event>`` for each event; the MCP server is ``trustchain-mcp``.
"""
