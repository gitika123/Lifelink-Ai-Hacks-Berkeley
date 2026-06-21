"""Notifications MCP client — agent-side consumer of the Notifications MCP (Issue 016).

The agent side (donor onboarding) consumes the Notifications MCP via a
lazy-imported client. Two backends, mirroring the FET-ledger pattern
(``src/lifelink/adapters/fet_ledger.py``):

* :class:`SeededNotificationsClient` — offline, no network, no ``mcp`` SDK.
  Returns clearly-labeled ``source="seeded"`` results. This is the fallback
  used by the test suite and by any demo environment without the ``mcp`` SDK
  installed.
* :class:`McpNotificationsClient` — spawns the real Notifications MCP server
  (``mcp_servers/notifications/server.py``) as a subprocess and calls its
  ``create_calendar_event`` / ``send_slack_message`` tools over the MCP protocol
  (stdio transport). Lazy-imports the ``mcp`` SDK; on any failure (``mcp`` missing,
  server spawn failure, tool call error, timeout) it degrades to
  :class:`SeededNotificationsClient` so the demo never hard-fails. This is the
  "REAL MCP server, not an in-process class" path.

Use :func:`get_notifications_client` to pick the backend: it returns a
:class:`McpNotificationsClient` when the ``mcp`` SDK is importable (the live demo
environment), otherwise a :class:`SeededNotificationsClient` (the test suite and
any credential-free environment). The MCP server itself uses its own seeded
provider when credentials are unset, so the full agent demo runs offline
with no keys while still narrating the MCP path.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

# Status labels (mirror mcp_servers.notifications.provider).
SOURCE_SEEDED = "seeded"
SOURCE_LIVE = "live"
SOURCE_MCP = "mcp"  # result came back over the MCP protocol (server-side source may differ)


# --------------------------------------------------------------------------- #
# Result type
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class NotificationResult:
    """Outcome of a notification send from the agent side.

    Fields
    ------
    success
        ``True`` if the notification was sent (or simulated), ``False`` on error.
    source
        ``"mcp"`` when the value came back over the MCP protocol,
        ``"seeded"`` for the in-process offline fallback. (The MCP server's
        own ``source`` — ``"live"`` vs ``"seeded"`` — is preserved in
        ``provider_source``.)
    provider_source
        The MCP server's reported source (``"live"`` / ``"seeded"``), or
        ``"seeded"`` for the in-process fallback.
    provider
        Backend name (``"slack"`` / ``"calendar"`` / ``"seeded"``).
    memo
        Free-text provenance note, surfaced in chat narration.
    event_id
        For calendar events, the event ID if one was created (real or simulated).
    """

    success: bool
    source: str
    provider_source: str
    provider: str
    memo: str = ""
    event_id: str = ""

    @property
    def is_seeded(self) -> bool:
        return self.source == SOURCE_SEEDED

    @property
    def used_mcp(self) -> bool:
        return self.source == SOURCE_MCP


@runtime_checkable
class NotificationsClient(Protocol):
    """Notifications boundary used by donor onboarding."""

    backend: str

    def create_calendar_event(
        self,
        donor_id: str,
        center_id: str,
        start_iso: str,
        summary: str,
        description: str = "",
    ) -> NotificationResult: ...

    def send_slack_message(
        self,
        channel: str,
        text: str,
    ) -> NotificationResult: ...


# --------------------------------------------------------------------------- #
# Seeded client (offline, no mcp SDK, no network)
# --------------------------------------------------------------------------- #


class SeededNotificationsClient:
    """In-process offline notifications client — labeled simulated sends.

    Always returns a labeled seeded result (``source="seeded"``) so callers
    can tell the value is the fallback and the demo runs without the ``mcp``
    SDK, credentials, or network access.
    """

    backend = "seeded"

    def create_calendar_event(
        self,
        donor_id: str,
        center_id: str,
        start_iso: str,
        summary: str,
        description: str = "",
    ) -> NotificationResult:
        simulated_id = f"sim_evt_{donor_id}_{start_iso.replace(':', '-')}"
        return NotificationResult(
            success=True,
            source=SOURCE_SEEDED,
            provider_source=SOURCE_SEEDED,
            provider=self.backend,
            memo=(
                f"[SIMULATED] Calendar event '{summary}' for {donor_id} at {center_id} "
                f"on {start_iso} (in-process offline fallback)"
            ),
            event_id=simulated_id,
        )

    def send_slack_message(
        self,
        channel: str,
        text: str,
    ) -> NotificationResult:
        return NotificationResult(
            success=True,
            source=SOURCE_SEEDED,
            provider_source=SOURCE_SEEDED,
            provider=self.backend,
            memo=(
                f"[SIMULATED] Slack message to {channel}: '{text}' "
                f"(in-process offline fallback)"
            ),
        )


# --------------------------------------------------------------------------- #
# MCP client (spawns the real Notifications MCP server over stdio)
# --------------------------------------------------------------------------- #


def _repo_root() -> Path:
    """Repo root from this file: src/lifelink/adapters/notifications_client.py."""
    return Path(__file__).resolve().parents[4]


class McpNotificationsClient:
    """Real Notifications MCP client — spawns the server and calls its tools.

    Spawns ``python -m mcp_servers.notifications.server`` as a subprocess, opens an
    MCP stdio session, and calls the ``create_calendar_event`` / ``send_slack_message``
    tools. Lazy-imports the ``mcp`` SDK; on any failure (``mcp`` missing, spawn failure,
    tool call error, timeout, malformed response) it degrades to
    :class:`SeededNotificationsClient` so the demo never hard-fails.

    Each call opens a fresh server process + session. This is intentionally
    simple and robust (no persistent event loop across sync calls); the donor
    onboarding flow calls notifications once per confirmation, so the per-call
    spawn cost is fine for the demo.
    """

    backend = "mcp"

    def __init__(self, server_command: list[str] | None = None) -> None:
        # Default command: spawn the notifications MCP server module with the same
        # interpreter. The repo root is added to PYTHONPATH so the subprocess
        # can import mcp_servers.
        if server_command is None:
            repo_root = _repo_root()
            server_command = [
                sys.executable,
                "-m",
                "mcp_servers.notifications.server",
            ]
            env = os.environ.copy()
            pythonpath = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = (
    f"{repo_root}{os.pathsep}{pythonpath}" if pythonpath else str(repo_root)
)
            self._server_command = server_command
            self._env = env
        else:
            self._server_command = server_command
            self._env = os.environ.copy()

    def _call_tool(self, tool_name: str, **kwargs) -> dict:
        """Call an MCP tool by spawning the server and running a stdio session.

        Returns the tool result dict, or falls back to a seeded result on any error.
        This method is synchronous but uses asyncio internally for the MCP client.
        """
        try:
            # Lazy-import mcp only when we actually try to use it
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client

            async def _async_call() -> dict:
                server_params = StdioServerParameters(
                    command=self._server_command[0],
                    args=self._server_command[1:],
                    env=self._env,
                )
                async with stdio_client(server_params) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        result = await session.call_tool(tool_name, kwargs)
                        # FastMCP returns the result in a specific format
                        if hasattr(result, "content") and result.content:
                            # Extract the actual data from the MCP response
                            content = result.content[0]
                            if hasattr(content, "text"):
                                return json.loads(content.text)
                        return {}

            return asyncio.run(_async_call())
        except Exception:
            # Any error: degrade to seeded client
            fallback = SeededNotificationsClient()
            if tool_name == "create_calendar_event":
                return fallback.create_calendar_event(
                    kwargs.get("donor_id", ""),
                    kwargs.get("center_id", ""),
                    kwargs.get("start_iso", ""),
                    kwargs.get("summary", ""),
                    kwargs.get("description", ""),
                ).__dict__
            elif tool_name == "send_slack_message":
                return fallback.send_slack_message(
                    kwargs.get("channel", ""),
                    kwargs.get("text", ""),
                ).__dict__
            else:
                return {
    "success": False,
    "source": "seeded",
    "provider": "fallback",
    "memo": "Unknown tool",
}

    def create_calendar_event(
        self,
        donor_id: str,
        center_id: str,
        start_iso: str,
        summary: str,
        description: str = "",
    ) -> NotificationResult:
        result_dict = self._call_tool(
            "create_calendar_event",
            donor_id=donor_id,
            center_id=center_id,
            start_iso=start_iso,
            summary=summary,
            description=description,
        )
        return NotificationResult(
            success=result_dict.get("success", False),
            source=SOURCE_MCP,
            provider_source=result_dict.get("source", SOURCE_SEEDED),
            provider=result_dict.get("provider", "calendar"),
            memo=result_dict.get("memo", ""),
            event_id=result_dict.get("event_id", ""),
        )

    def send_slack_message(
        self,
        channel: str,
        text: str,
    ) -> NotificationResult:
        result_dict = self._call_tool(
            "send_slack_message",
            channel=channel,
            text=text,
        )
        return NotificationResult(
            success=result_dict.get("success", False),
            source=SOURCE_MCP,
            provider_source=result_dict.get("source", SOURCE_SEEDED),
            provider=result_dict.get("provider", "slack"),
            memo=result_dict.get("memo", ""),
        )


# --------------------------------------------------------------------------- #
# Client factory
# --------------------------------------------------------------------------- #


def get_notifications_client() -> NotificationsClient:
    """Return an MCP client if the SDK is importable, otherwise seeded.

    The MCP client is selected when the ``mcp`` SDK can be imported (the live
    demo environment with ``pip install -e ".[geo-mcp]"`` or similar). If the
    SDK is missing, the seeded client is used so the test suite and credential-free
    environments run without errors.
    """
    try:
        import mcp  # noqa: F401

        return McpNotificationsClient()
    except Exception:
        return SeededNotificationsClient()


# Re-exported for convenience
__all__ = [
    "SOURCE_SEEDED",
    "SOURCE_LIVE",
    "SOURCE_MCP",
    "NotificationResult",
    "NotificationsClient",
    "SeededNotificationsClient",
    "McpNotificationsClient",
    "get_notifications_client",
]