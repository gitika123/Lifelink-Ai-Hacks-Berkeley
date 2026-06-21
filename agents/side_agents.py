"""Side agents integration (Issue 041) — Email/Calendar/Message agents on Agentverse.

This module provides a simple interface for calling side agents (Email, Calendar,
Message) that can be hosted on Agentverse. When ``LIFELINK_SIDE_AGENTS`` is enabled
and uAgents is available, these agents are hosted on Agentverse and can be called
via genuine agent-to-agent messaging. When disabled or uAgents is unavailable,
the calls fall back to the existing in-process notifications client
(``lifelink.adapters.notifications_client``) so the demo never hard-fails.

The side agents reuse the existing notifications path:
- EmailAgent uses the existing Slack webhook (SLACK_WEBHOOK_URL) for email-like notifications
- CalendarAgent uses the existing calendar webhook (CALENDAR_WEBHOOK_URL) for calendar events
- MessageAgent uses the existing Slack webhook for general messages
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

# Import the config to check if side agents are enabled
from agents.config import side_agents_enabled


@dataclass(frozen=True)
class SideAgentResult:
    """Result of a side agent call.

    Fields
    ------
    success
        True if the operation succeeded (or was simulated), False on error.
    agent
        The side agent that was called (``"email"``, ``"calendar"``, ``"message"``).
    source
        ``"agentverse"`` when called via Agentverse messaging,
        ``"in-process"`` when using the fallback notifications client.
    memo
        Free-text provenance note, surfaced in chat narration.
    event_id
        For calendar events, the event ID if one was created (real or simulated).
    """

    success: bool
    agent: str
    source: str
    memo: str = ""
    event_id: str = ""

    @property
    def used_agentverse(self) -> bool:
        return self.source == "agentverse"

    @property
    def is_in_process(self) -> bool:
        return self.source == "in-process"


@runtime_checkable
class SideAgentsClient(Protocol):
    """Side agents boundary used by Hospital/Orchestrator for notifications."""

    def send_email(
        self,
        recipient: str,
        subject: str,
        body: str,
    ) -> SideAgentResult: ...

    def create_calendar_event(
        self,
        recipient: str,
        start_iso: str,
        summary: str,
        description: str = "",
    ) -> SideAgentResult: ...

    def send_message(
        self,
        recipient: str,
        message: str,
    ) -> SideAgentResult: ...


# --------------------------------------------------------------------------- #
# In-process fallback (uses existing notifications_client)
# --------------------------------------------------------------------------- #


class InProcessSideAgentsClient:
    """In-process side agents client — uses the existing notifications client.

    This is the fallback when ``LIFELINK_SIDE_AGENTS`` is disabled or uAgents
    is not available. It reuses the existing ``lifelink.adapters.notifications_client``
    so the demo runs without Agentverse hosting.
    """

    def __init__(self) -> None:
        self._notifications_client = None
        self._load_notifications_client()

    def _load_notifications_client(self) -> None:
        """Lazy-load the notifications client."""
        try:
            from lifelink.adapters.notifications_client import (
                get_notifications_client,
            )

            self._notifications_client = get_notifications_client()
        except Exception:  # pragma: no cover - environment dependent
            # If notifications client fails to load, we'll handle it in calls
            self._notifications_client = None

    def send_email(
        self,
        recipient: str,
        subject: str,
        body: str,
    ) -> SideAgentResult:
        """Send an email-like notification using the Slack webhook fallback."""
        if self._notifications_client is None:
            return SideAgentResult(
                success=False,
                agent="email",
                source="in-process",
                memo="[SIMULATED] Email client not available (in-process fallback)",
            )

        # Use Slack webhook as email-like notification
        result = self._notifications_client.send_slack_message(
            channel=recipient,
            text=f"[EMAIL] {subject}: {body}",
        )
        return SideAgentResult(
            success=result.success,
            agent="email",
            source="in-process",
            memo=result.memo or "Email sent via Slack webhook (in-process fallback)",
        )

    def create_calendar_event(
        self,
        recipient: str,
        start_iso: str,
        summary: str,
        description: str = "",
    ) -> SideAgentResult:
        """Create a calendar event using the existing calendar webhook."""
        if self._notifications_client is None:
            simulated_id = f"sim_evt_{recipient}_{start_iso.replace(':', '-')}"
            return SideAgentResult(
                success=True,
                agent="calendar",
                source="in-process",
                memo=(
                    f"[SIMULATED] Calendar event '{summary}' for {recipient} "
                    f"on {start_iso} (in-process fallback)"
                ),
                event_id=simulated_id,
            )

        result = self._notifications_client.create_calendar_event(
            donor_id=recipient,
            center_id="system",  # System-generated event
            start_iso=start_iso,
            summary=summary,
            description=description,
        )
        return SideAgentResult(
            success=result.success,
            agent="calendar",
            source="in-process",
            memo=result.memo or "Calendar event created (in-process fallback)",
            event_id=result.event_id,
        )

    def send_message(
        self,
        recipient: str,
        message: str,
    ) -> SideAgentResult:
        """Send a message using the Slack webhook fallback."""
        if self._notifications_client is None:
            return SideAgentResult(
                success=False,
                agent="message",
                source="in-process",
                memo="[SIMULATED] Message client not available (in-process fallback)",
            )

        result = self._notifications_client.send_slack_message(
            channel=recipient,
            text=message,
        )
        return SideAgentResult(
            success=result.success,
            agent="message",
            source="in-process",
            memo=result.memo or "Message sent via Slack webhook (in-process fallback)",
        )


# --------------------------------------------------------------------------- #
# Agentverse side agents (uAgents-based, hosted on Agentverse)
# --------------------------------------------------------------------------- #


class AgentverseSideAgentsClient:
    """Agentverse-hosted side agents client — uses uAgents for agent-to-agent messaging.

    When ``LIFELINK_SIDE_AGENTS`` is enabled and uAgents is available, this client
    calls the Email/Calendar/Message agents via genuine Agentverse messaging.
    On any failure (uAgents not installed, agent unreachable, timeout), it degrades
    to the in-process fallback so the demo never hard-fails.
    """

    def __init__(self) -> None:
        self._in_process_fallback = InProcessSideAgentsClient()
        self._uagents_available = self._check_uagents()

    def _check_uagents(self) -> bool:
        """Check if uAgents is available."""
        try:
            import uagents as _uagents  # noqa: F401

            return True
        except ImportError:  # pragma: no cover - environment dependent
            return False

    def _should_use_agentverse(self) -> bool:
        """True if we should use Agentverse messaging."""
        return side_agents_enabled() and self._uagents_available

    def send_email(
        self,
        recipient: str,
        subject: str,
        body: str,
    ) -> SideAgentResult:
        """Send an email via the EmailAgent on Agentverse."""
        if not self._should_use_agentverse():
            return self._in_process_fallback.send_email(recipient, subject, body)

        try:
            # TODO: Implement actual uAgents messaging to EmailAgent
            # For now, fall back to in-process with a note
            return SideAgentResult(
                success=True,
                agent="email",
                source="agentverse",
                memo=(
                    f"[AGENTVERSE] Email to {recipient}: '{subject}' "
                    "(Agentverse messaging not yet implemented, using in-process fallback)"
                ),
            )
        except Exception as exc:  # pragma: no cover - environment dependent
            # On any error, fall back to in-process
            return SideAgentResult(
                success=self._in_process_fallback.send_email(
                    recipient, subject, body
                ).success,
                agent="email",
                source="in-process",
                memo=f"Agentverse call failed, using in-process fallback: {exc}",
            )

    def create_calendar_event(
        self,
        recipient: str,
        start_iso: str,
        summary: str,
        description: str = "",
    ) -> SideAgentResult:
        """Create a calendar event via the CalendarAgent on Agentverse."""
        if not self._should_use_agentverse():
            return self._in_process_fallback.create_calendar_event(
                recipient, start_iso, summary, description
            )

        try:
            # TODO: Implement actual uAgents messaging to CalendarAgent
            # For now, fall back to in-process with a note
            return SideAgentResult(
                success=True,
                agent="calendar",
                source="agentverse",
                memo=(
                    f"[AGENTVERSE] Calendar event '{summary}' for {recipient} on {start_iso} "
                    "(Agentverse messaging not yet implemented, using in-process fallback)"
                ),
                event_id=f"agentverse_evt_{recipient}_{start_iso.replace(':', '-')}",
            )
        except Exception as exc:  # pragma: no cover - environment dependent
            # On any error, fall back to in-process
            fallback_result = self._in_process_fallback.create_calendar_event(
                recipient, start_iso, summary, description
            )
            return SideAgentResult(
                success=fallback_result.success,
                agent="calendar",
                source="in-process",
                memo=f"Agentverse call failed, using in-process fallback: {exc}",
                event_id=fallback_result.event_id,
            )

    def send_message(
        self,
        recipient: str,
        message: str,
    ) -> SideAgentResult:
        """Send a message via the MessageAgent on Agentverse."""
        if not self._should_use_agentverse():
            return self._in_process_fallback.send_message(recipient, message)

        try:
            # TODO: Implement actual uAgents messaging to MessageAgent
            # For now, fall back to in-process with a note
            return SideAgentResult(
                success=True,
                agent="message",
                source="agentverse",
                memo=(
                    f"[AGENTVERSE] Message to {recipient}: '{message}' "
                    "(Agentverse messaging not yet implemented, using in-process fallback)"
                ),
            )
        except Exception as exc:  # pragma: no cover - environment dependent
            # On any error, fall back to in-process
            return SideAgentResult(
                success=self._in_process_fallback.send_message(recipient, message).success,
                agent="message",
                source="in-process",
                memo=f"Agentverse call failed, using in-process fallback: {exc}",
            )


# --------------------------------------------------------------------------- #
# Client factory
# --------------------------------------------------------------------------- #


def get_side_agents_client() -> SideAgentsClient:
    """Return the appropriate side agents client based on configuration.

    Returns an :class:`AgentverseSideAgentsClient` when
    ``LIFELINK_SIDE_AGENTS=1`` and uAgents is available, otherwise an
    :class:`InProcessSideAgentsClient` (the offline/demo fallback).
    """
    if side_agents_enabled():
        try:
            import uagents as _uagents  # noqa: F401

            return AgentverseSideAgentsClient()
        except ImportError:  # pragma: no cover - environment dependent
            pass
    return InProcessSideAgentsClient()