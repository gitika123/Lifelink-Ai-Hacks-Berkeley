"""Notifications MCP server package (Issue 016).

A genuine MCP server (``server.py``) exposing ``create_calendar_event`` /
``send_slack_message`` tools over the MCP protocol, plus the dependency-free
provider (``provider.py``) and tool handlers (``handlers.py``) it wraps.

The ``mcp`` SDK is an OPTIONAL dependency for this package ONLY — it is lazy-
imported inside ``server._build_server`` so importing ``provider`` / ``handlers``
(and running their unit tests) never requires ``mcp`` to be installed.
"""