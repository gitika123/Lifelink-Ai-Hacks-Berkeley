"""Local MCP/tool servers for LifeLink.

Each subpackage is a standalone MCP server process (Issue 017+). The MCP SDK
(``mcp``) is an OPTIONAL dependency for these servers ONLY — it is never
imported by the core ``lifelink`` runtime, so ``pyproject.toml``
``dependencies = []`` stays empty and the demo/test suite runs without it.
"""
