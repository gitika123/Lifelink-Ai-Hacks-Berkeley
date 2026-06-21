"""Notifications MCP tool handlers (Issue 016).

Pure, dependency-free functions that take a :class:`NotificationsProvider` and return
JSON-serializable dicts. Kept separate from :mod:`server` (which imports the
optional ``mcp`` SDK) so the handlers can be unit-tested without ``mcp``
installed — the test suite only depends on the stdlib + the provider.

Each handler returns a dict with the result plus provenance fields
(``source``, ``provider``, ``memo``) so downstream consumers (donor onboarding,
chat narration) can tell whether the value came from a live provider
or the labeled seeded fallback.
"""

from __future__ import annotations

from .provider import (
    SOURCE_LIVE,
    SOURCE_SEEDED,
    NotificationResult,
    NotificationsProvider,
)


def create_calendar_event_handler(
    provider: NotificationsProvider,
    donor_id: str,
    center_id: str,
    start_iso: str,
    summary: str,
    description: str = "",
) -> dict:
    """Create a calendar event for a donor appointment.

    Returns ``{"success", "source", "provider", "memo", "event_id"}``.
    ``source`` is ``"live"`` for a real provider response or ``"seeded"`` for
    the labeled offline fallback.
    """
    if not donor_id or not donor_id.strip():
        raise ValueError("donor_id must be a non-empty string")
    if not center_id or not center_id.strip():
        raise ValueError("center_id must be a non-empty string")
    if not start_iso or not start_iso.strip():
        raise ValueError("start_iso must be a non-empty ISO datetime string")
    if not summary or not summary.strip():
        raise ValueError("summary must be a non-empty string")

    result: NotificationResult = provider.create_calendar_event(
        donor_id, center_id, start_iso, summary, description
    )
    return {
        "success": result.success,
        "source": result.source,
        "provider": result.provider,
        "memo": result.memo,
        "event_id": result.event_id,
    }


def send_slack_message_handler(
    provider: NotificationsProvider,
    channel: str,
    text: str,
) -> dict:
    """Send a Slack message to a channel.

    Returns ``{"success", "source", "provider", "memo"}``.
    ``source`` is ``"live"`` for a real provider response or ``"seeded"`` for
    the labeled offline fallback.
    """
    if not channel or not channel.strip():
        raise ValueError("channel must be a non-empty string")
    if not text or not text.strip():
        raise ValueError("text must be a non-empty string")

    result: NotificationResult = provider.send_slack_message(channel, text)
    return {
        "success": result.success,
        "source": result.source,
        "provider": result.provider,
        "memo": result.memo,
    }


# Re-exported for convenience so callers can compare sources without importing
# the provider module separately.
__all__ = [
    "SOURCE_LIVE",
    "SOURCE_SEEDED",
    "create_calendar_event_handler",
    "send_slack_message_handler",
]