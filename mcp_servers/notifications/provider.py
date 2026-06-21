"""Notifications providers for the Notifications MCP server (Issue 016).

This module is dependency-free (standard library only) so it can be imported and
unit-tested without the optional ``mcp`` SDK. The :mod:`server` module wires
these providers into FastMCP tools.

Two backends, mirroring the FET-ledger pattern (``src/lifelink/adapters/fet_ledger.py``):

* :class:`SeededNotificationsProvider` — offline, no network, no API key. Returns
  clearly-labeled ``source="seeded"`` results so downstream code (donor onboarding,
  chat narration) can tell it is the fallback. This is the "runs without credentials"
  seam — the demo never hard-depends on notification services.
* :class:`LiveNotificationsProvider` — real notification sends (calendar event via
  webhook, Slack message via incoming webhook) when credentials are configured.
  Uses ``urllib`` (stdlib) so no third-party HTTP client is required, and degrades
  to a labeled seeded result on any failure (missing key, network error, non-200,
  malformed JSON) so the server never raises out of a tool call.

Use :func:`get_notifications_provider` to pick the backend from environment variables:
it returns a :class:`LiveNotificationsProvider` only when credentials are set,
otherwise a :class:`SeededNotificationsProvider`. The live provider still degrades
to a seeded result per-call when the service is unreachable, so the MCP server
never hard-fails even when a real provider is selected.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

# Status labels written to ``NotificationResult.source`` and event/chat narration.
SOURCE_SEEDED = "seeded"
SOURCE_LIVE = "live"


def _get_slack_webhook_url() -> str | None:
    """Get the Slack webhook URL from environment (dynamic for testability)."""
    return os.getenv("SLACK_WEBHOOK_URL")


def _get_calendar_webhook_url() -> str | None:
    """Get the calendar webhook URL from environment (dynamic for testability)."""
    return os.getenv("CALENDAR_WEBHOOK_URL")


# --------------------------------------------------------------------------- #
# Result type
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class NotificationResult:
    """Outcome of a notification send.

    Fields
    ------
    success
        ``True`` if the notification was sent (or simulated), ``False`` on error.
    source
        ``"seeded"`` for the labeled offline fallback, ``"live"`` for a real
        provider response.
    provider
        Backend name (``"seeded"`` / ``"slack"`` / ``"calendar"``).
    memo
        Free-text note. For the seeded fallback this explains WHY real send
        was not used (e.g. ``"no SLACK_WEBHOOK_URL configured"``).
    event_id
        For calendar events, the event ID if one was created (real or simulated).
    """

    success: bool
    source: str
    provider: str
    memo: str = ""
    event_id: str = ""

    @property
    def is_seeded(self) -> bool:
        return self.source == SOURCE_SEEDED


@runtime_checkable
class NotificationsProvider(Protocol):
    """Notifications boundary used by the MCP tool handlers."""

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
# Seeded provider (offline, no network, no key)
# --------------------------------------------------------------------------- #


class SeededNotificationsProvider:
    """Offline notifications provider — labeled simulated sends.

    Always returns a labeled seeded result (``source="seeded"``) so downstream
    code (donor onboarding, chat narration) can tell it is the fallback and
    the demo never makes a network call or requires API keys.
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
        # Simulate a calendar event with a deterministic fake ID
        simulated_id = f"sim_evt_{donor_id}_{start_iso.replace(':', '-')}"
        return NotificationResult(
            success=True,
            source=SOURCE_SEEDED,
            provider=self.backend,
            memo=(
                f"[SIMULATED] Calendar event '{summary}' for {donor_id} at {center_id} "
                f"on {start_iso} (no CALENDAR_WEBHOOK_URL configured)"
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
            provider=self.backend,
            memo=(
                f"[SIMULATED] Slack message to {channel}: '{text}' "
                f"(no SLACK_WEBHOOK_URL configured)"
            ),
        )


# --------------------------------------------------------------------------- #
# Live provider (real calendar + Slack sends via webhooks, gated on credentials)
# --------------------------------------------------------------------------- #


class LiveNotificationsProvider:
    """Real notifications provider backed by webhooks.

    Uses ``urllib`` (stdlib) so no third-party HTTP client is required. Degrades
    to a labeled seeded result on any failure (missing key, network error, non-200,
    malformed JSON) so the server never hard-fails.
    """

    backend = "live"

    def create_calendar_event(
        self,
        donor_id: str,
        center_id: str,
        start_iso: str,
        summary: str,
        description: str = "",
    ) -> NotificationResult:
        """Create a calendar event via webhook (or degrade to seeded)."""
        calendar_webhook_url = _get_calendar_webhook_url()
        if not calendar_webhook_url:
            # Fall back to seeded when no webhook URL is configured
            return SeededNotificationsProvider().create_calendar_event(
                donor_id, center_id, start_iso, summary, description
            )

        try:
            payload = {
                "donor_id": donor_id,
                "center_id": center_id,
                "start_iso": start_iso,
                "summary": summary,
                "description": description,
            }
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                calendar_webhook_url,
                data=data,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as response:
                if response.status == 200:
                    result = json.loads(response.read().decode("utf-8"))
                    event_id = result.get(
    "event_id", f"evt_{donor_id}_{start_iso.replace(':', '-')}"
)
                    return NotificationResult(
                        success=True,
                        source=SOURCE_LIVE,
                        provider="calendar",
                        memo=f"Calendar event '{summary}' created via webhook",
                        event_id=event_id,
                    )
                else:
                    # Non-200 response: degrade to seeded
                    return SeededNotificationsProvider().create_calendar_event(
                        donor_id, center_id, start_iso, summary, description
                    )
        except Exception as e:
            # Any error: degrade to seeded with error note
            return NotificationResult(
                success=True,  # Still return success so the flow continues
                source=SOURCE_SEEDED,
                provider="calendar",
                memo=(
                    f"[SIMULATED] Calendar event '{summary}' (webhook error: {str(e)}) "
                    f"- using seeded fallback"
                ),
                event_id=f"sim_evt_{donor_id}_{start_iso.replace(':', '-')}",
            )

    def send_slack_message(
        self,
        channel: str,
        text: str,
    ) -> NotificationResult:
        """Send a Slack message via incoming webhook (or degrade to seeded)."""
        slack_webhook_url = _get_slack_webhook_url()
        if not slack_webhook_url:
            # Fall back to seeded when no webhook URL is configured
            return SeededNotificationsProvider().send_slack_message(channel, text)

        try:
            payload = {"channel": channel, "text": text}
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                slack_webhook_url,
                data=data,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as response:
                if response.status == 200:
                    return NotificationResult(
                        success=True,
                        source=SOURCE_LIVE,
                        provider="slack",
                        memo=f"Slack message posted to {channel}",
                    )
                else:
                    # Non-200 response: degrade to seeded
                    return SeededNotificationsProvider().send_slack_message(channel, text)
        except Exception as e:
            # Any error: degrade to seeded with error note
            return NotificationResult(
                success=True,  # Still return success so the flow continues
                source=SOURCE_SEEDED,
                provider="slack",
                memo=(
                    f"[SIMULATED] Slack message to {channel} (webhook error: {str(e)}) "
                    f"- using seeded fallback"
                ),
            )


# --------------------------------------------------------------------------- #
# Provider factory
# --------------------------------------------------------------------------- #


def get_notifications_provider() -> NotificationsProvider:
    """Return a live provider if any credential is set, otherwise seeded.

    The live provider is selected when at least one of SLACK_WEBHOOK_URL or
    CALENDAR_WEBHOOK_URL is configured. If neither is set, the seeded provider
    is used so the demo runs without credentials.
    """
    if _get_slack_webhook_url() or _get_calendar_webhook_url():
        return LiveNotificationsProvider()
    return SeededNotificationsProvider()


# Re-exported for convenience so callers can compare sources without importing
# the provider module separately.
__all__ = [
    "SOURCE_LIVE",
    "SOURCE_SEEDED",
    "NotificationResult",
    "NotificationsProvider",
    "SeededNotificationsProvider",
    "LiveNotificationsProvider",
    "get_notifications_provider",
]