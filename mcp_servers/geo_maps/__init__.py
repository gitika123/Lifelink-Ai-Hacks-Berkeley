"""Geo/Maps MCP server package (Issue 017).

A genuine MCP server (``server.py``) exposing ``distance`` / ``eta`` /
``geocode`` tools over the MCP protocol, plus the dependency-free provider
(``provider.py``) and tool handlers (``handlers.py``) it wraps.

The ``mcp`` SDK is an OPTIONAL dependency for this package ONLY — it is lazy-
imported inside ``server._build_server`` so importing ``provider`` / ``handlers``
(and running their unit tests) never requires ``mcp`` to be installed.
"""
