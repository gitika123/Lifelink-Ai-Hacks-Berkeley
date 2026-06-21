"""Notifications MCP server (Issue 016) — a genuine MCP server process.

Exposes two tools over the MCP protocol via the official MCP Python SDK
(``mcp`` — the ``FastMCP`` high-level server):

* ``create_calendar_event`` — create a calendar event for a donor appointment.
* ``send_slack_message`` — send a Slack message to a channel.

This is a REAL MCP server, not an in-process class. Run it as a standalone
process over the stdio transport::

    python -m mcp_servers.notifications.server

or, when the ``mcp`` SDK is installed in the demo environment, the agent-side
client (``src/lifelink/adapters/notifications_client.py``) spawns this module as a
subprocess and calls its tools over the MCP protocol.

DEPENDENCY ISOLATION: ``mcp`` is an OPTIONAL dependency for ``mcp_servers/``
ONLY. It is NOT declared in the core lifelink runtime
(``pyproject.toml`` ``dependencies = []`` stays empty). This module lazy-imports
``mcp`` and raises a clear ``ImportError`` when it is missing, so importing the
``mcp_servers`` package never breaks the core runtime or the test suite.

OFFLINE-SAFE: the server uses :func:`get_notifications_provider`, which returns the
seeded offline provider unless credentials are set. So the server runs with
no API keys and no network, returning clearly-labeled seeded results — the same
spirit as the FET ledger's simulated fallback.
"""

from __future__ import annotations

from .handlers import create_calendar_event_handler, send_slack_message_handler
from .provider import get_notifications_provider


def _build_server():  # type: ignore[no-untyped-def]
    """Build and return the FastMCP server with the notifications tools registered.

    Lazy-imports ``mcp`` so this module is importable (for the provider/handler
    re-exports) even when the SDK is not installed; only calling
    :func:`_build_server` / :func:`main` requires it.
    """
    from mcp.server.fastmcp import FastMCP

    provider = get_notifications_provider()

    mcp = FastMCP("LifeLink Notifications")

    @mcp.tool()
    def create_calendar_event(
        donor_id: str,
        center_id: str,
        start_iso: str,
        summary: str,
        description: str = "",
    ) -> dict:
        """Create a calendar event for a donor appointment.

        Returns a dict with ``success``, ``source``, ``provider``, ``memo``,
        and ``event_id``. ``source="seeded"`` marks the offline fallback;
        ``source="live"`` marks a real provider response.

        Args
        ----
        donor_id
            The donor's unique identifier.
        center_id
            The blood center's unique identifier.
        start_iso
            The appointment start time as an ISO-8601 string (e.g., "2024-06-20T14:30:00").
        summary
            The calendar event title (e.g., "Blood Donation Appointment").
        description
            Optional detailed description of the appointment.
        """
        return create_calendar_event_handler(
            provider, donor_id, center_id, start_iso, summary, description
        )

    @mcp.tool()
    def send_slack_message(
        channel: str,
        text: str,
    ) -> dict:
        """Send a Slack message to a channel.

        Returns a dict with ``success``, ``source``, ``provider``, and ``memo``.
        ``source="seeded"`` marks the offline fallback; ``source="live"`` marks
        a real provider response.

        Args
        ----
        channel
            The Slack channel name (e.g., "#blood-donations").
        text
            The message text to send.
        """
        return send_slack_message_handler(provider, channel, text)

    return mcp


def main() -> None:
    """Run the Notifications MCP server over the stdio transport."""
    mcp = _build_server()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()