"""Donor Personal Agent for self-service onboarding (Issue 015).

This agent provides a second ASI:One front door where a human can say
"I want to donate blood" and be guided end-to-end: discover nearby centers,
deterministic triage, intake Q&A handled by the chosen Center agent over
real uAgent messaging, and donor registration persisted at that center.

The core logic lives in ``handle_chat_text`` so it is unit-testable without
uAgents. The thin chat protocol envelope lives in ``donor_chat_protocol.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from lifelink.adapters.geo_maps_client import get_geo_client
from lifelink.adapters.notifications_client import get_notifications_client
from lifelink.domain.enums import BloodType
from lifelink.domain.models import Donor, Notification
from lifelink.orchestrator.triage_hook import rank_centers_by_origin, triage_narration
from lifelink.persistence.repositories import LifeLinkRepositories

from .shared import agent_log

if TYPE_CHECKING:
    from lifelink.adapters.geo_maps_client import GeoClient
    from lifelink.adapters.notifications_client import NotificationsClient


@dataclass
class IntakeSession:
    """Lightweight in-memory session state for multi-turn intake Q&A."""

    # "start" | "collecting" | "submitting" | "confirming" | "complete" | "error"
    step: str = "start"
    blood_type: BloodType | None = None
    last_donation: str | None = None  # ISO date string
    availability: str | None = None
    chosen_center_id: str | None = None
    triage_entries: list = field(default_factory=list)
    error_message: str | None = None
    donor_id: str | None = None  # Set after successful registration
    appointment_time: str | None = None  # ISO datetime string for the appointment


class DonorOnboardingAgent:
    """Donor Personal Agent — guides donors through onboarding and registration.

    The chat handler detects donate intent, discovers centers, runs deterministic
    triage, collects intake fields via Q&A, submits to the chosen Center agent,
    and confirms registration. Intake Q&A is handled via agent-to-agent messaging
    when available, with an in-process fallback for offline/demo safety.
    """

    def __init__(
        self,
        repos: LifeLinkRepositories,
        geo_client: GeoClient | None = None,
        notifications_client: NotificationsClient | None = None,
        origin_coords: tuple[float, float] | None = None,
    ) -> None:
        self._repos = repos
        self._geo_client = geo_client
        self._notifications_client = notifications_client
        self._origin_coords = origin_coords
        self._sessions: dict[str, IntakeSession] = {}

    @property
    def name(self) -> str:
        return "DonorOnboardingAgent"

    def _get_or_create_session(self, session_id: str) -> IntakeSession:
        """Get or create a session for multi-turn intake."""
        if session_id not in self._sessions:
            self._sessions[session_id] = IntakeSession()
        return self._sessions[session_id]

    def _detect_donate_intent(self, text: str) -> bool:
        """Detect if the user wants to donate blood."""
        text_lower = text.lower()
        donate_keywords = [
            "donate", "donation", "give blood", "blood donation",
            "want to donate", "i want to donate", "i'd like to donate",
        ]
        return any(keyword in text_lower for keyword in donate_keywords)

    def _parse_intake_fields(self, text: str) -> dict:
        """Parse intake fields from a single message (deterministic path).

        Looks for blood type, last donation date, and availability window.
        Returns a dict with any extracted fields.
        """
        fields = {}
        text_lower = text.lower()

        # Blood type parsing
        blood_type_map = {
            "ab+": BloodType.AB_POS, "ab positive": BloodType.AB_POS,
            "ab-": BloodType.AB_NEG, "ab negative": BloodType.AB_NEG,
            "a+": BloodType.A_POS, "a positive": BloodType.A_POS,
            "a-": BloodType.A_NEG, "a negative": BloodType.A_NEG,
            "b+": BloodType.B_POS, "b positive": BloodType.B_POS,
            "b-": BloodType.B_NEG, "b negative": BloodType.B_NEG,
            "o+": BloodType.O_POS, "o positive": BloodType.O_POS,
            "o-": BloodType.O_NEG, "o negative": BloodType.O_NEG,
        }
        for keyword, bt in blood_type_map.items():
            if keyword in text_lower:
                fields["blood_type"] = bt
                break

        # Last donation date (ISO format or common patterns)
        import re
        date_patterns = [
            r"\d{4}-\d{2}-\d{2}",  # ISO format
            r"\d{1,2}/\d{1,2}/\d{4}",  # US format
        ]
        for pattern in date_patterns:
            match = re.search(pattern, text)
            if match:
                fields["last_donation"] = match.group(0)
                break

        # Availability window (free text)
        availability_keywords = [
            "weekday", "weekend", "morning", "afternoon", "evening",
            "any time", "flexible", "available",
        ]
        for keyword in availability_keywords:
            if keyword in text_lower:
                fields["availability"] = keyword
                break

        return fields

    def _discover_centers(self) -> list[str]:
        """Discover all available centers."""
        centers = self._repos.centers.list()
        return [c.id for c in centers]

    def _triage_centers(self, center_ids: list[str]) -> list:
        """Rank centers by ETA from the donor's origin."""
        geo_client = self._geo_client or get_geo_client()
        return rank_centers_by_origin(
            self._repos,
            self._origin_coords,
            center_ids,
            geo_client=geo_client,
        )

    def _submit_intake_to_center(
        self,
        center_id: str,
        intake_data: dict,
        now: datetime,
    ) -> tuple[bool, str, str | None]:
        """Submit intake data to the chosen Center agent.

        Returns (success, message, donor_id). This is the in-process fallback.
        The real uAgents messaging path is implemented in intake_protocol.py.
        """
        # In-process fallback: validate and persist directly
        try:
            blood_type = intake_data.get("blood_type")
            if not blood_type:
                return False, "Blood type is required", None

            # Generate a human-readable donor ID (Issue 008)
            center_code = center_id.upper().replace("-", "")[:4]
            donor_id = (
                f"DNR-{center_code}-{datetime.now().strftime('%Y%m%d')}-"
                f"{len(self._repos.donors.list()) + 1:04d}"
            )

            # Parse last donation date
            last_donation = None
            if intake_data.get("last_donation"):
                try:
                    last_donation = datetime.fromisoformat(intake_data["last_donation"])
                except ValueError:
                    # Try US format
                    try:
                        month, day, year = map(int, intake_data["last_donation"].split("/"))
                        last_donation = datetime(year, month, day)
                    except (ValueError, AttributeError):
                        pass

            # Create the Donor record
            donor = Donor(
                id=donor_id,
                blood_type=blood_type,
                last_donation=last_donation,
                available=True,
                auto_accept=True,
            )

            # Persist the donor
            self._repos.donors.replace(donor)

            # Add donor ID to the center
            center = self._repos.centers.get(center_id)
            if center is not None:
                updated_donor_ids = list(center.donor_ids)
                if donor_id not in updated_donor_ids:
                    updated_donor_ids.append(donor_id)
                    from lifelink.domain.models import Center
                    updated_center = Center(
                        id=center.id,
                        name=center.name,
                        location=center.location,
                        donor_ids=updated_donor_ids,
                        merchant_config=center.merchant_config,
                        sla_config=center.sla_config,
                        lat=center.lat,
                        lng=center.lng,
                    )
                    self._repos.centers.replace(updated_center)

            return True, f"Successfully registered as donor {donor_id} at {center_id}", donor_id

        except Exception as e:
            agent_log(self.name, f"Intake submission error: {e}")
            return False, f"Registration failed: {str(e)}", None

    def _send_notifications(
        self,
        donor_id: str,
        center_id: str,
        appointment_time: str,
    ) -> list[str]:
        """Send calendar event and Slack message via the Notifications MCP.

        Returns a list of narration lines describing the MCP calls and results.
        Persists Notification records for each send.
        """
        narration_lines = []
        notifications_client = self._notifications_client or get_notifications_client()

        # Create calendar event
        try:
            calendar_result = notifications_client.create_calendar_event(
                donor_id=donor_id,
                center_id=center_id,
                start_iso=appointment_time,
                summary="Blood Donation Appointment",
                description=f"Blood donation appointment for donor {donor_id} at {center_id}",
            )
            narration_lines.append(
                f"🔌 MCP notifications.create_calendar_event → {calendar_result.memo}"
            )

            # Persist notification record
            notification = Notification(
                id=f"notif-cal-{donor_id}-{appointment_time.replace(':', '-')}",
                donor_id=donor_id,
                type=(
    "calendar_event"
    if calendar_result.provider_source == "live"
    else "mocked_calendar"
),
                payload={
                    "center_id": center_id,
                    "appointment_time": appointment_time,
                    "event_id": calendar_result.event_id,
                    "provider": calendar_result.provider,
                },
                timestamp=appointment_time,
            )
            self._repos.notifications.replace(notification)
        except Exception as e:
            agent_log(self.name, f"Calendar notification error: {e}")
            narration_lines.append(
                f"🔌 MCP notifications.create_calendar_event → failed ({str(e)})"
            )

        # Send Slack message
        try:
            slack_result = notifications_client.send_slack_message(
                channel="#blood-donations",
                text=(
    f"New blood donation appointment: {donor_id} at "
    f"{center_id} on {appointment_time}"
),
            )
            narration_lines.append(
                f"🔌 MCP notifications.send_slack_message → {slack_result.memo}"
            )

            # Persist notification record
            notification = Notification(
                id=f"notif-slack-{donor_id}-{appointment_time.replace(':', '-')}",
                donor_id=donor_id,
                type=(
    "slack_message"
    if slack_result.provider_source == "live"
    else "mocked_notification"
),
                payload={
                    "channel": "#blood-donations",
                    "message": (
                        f"New blood donation appointment: {donor_id} at "
                        f"{center_id} on {appointment_time}"
                    ),
                    "provider": slack_result.provider,
                },
                timestamp=appointment_time,
            )
            self._repos.notifications.replace(notification)
        except Exception as e:
            agent_log(self.name, f"Slack notification error: {e}")
            narration_lines.append(
                f"🔌 MCP notifications.send_slack_message → failed ({str(e)})"
            )

        return narration_lines

    def handle_chat_text(
        self,
        text: str,
        now: datetime,
        session_id: str = "default",
    ) -> str:
        """Handle a chat message from ASI:One.

        This is the testable core — it detects donate intent, discovers centers,
        runs triage, collects intake fields, submits to the chosen center, and
        confirms registration. Multi-turn intake uses lightweight in-memory session
        state keyed by session_id.
        """
        session = self._get_or_create_session(session_id)

        # Start of flow
        if session.step == "start":
            if not self._detect_donate_intent(text):
                return (
                    "I'm the LifeLink Donor Personal Agent. "
                    "Say 'I want to donate blood' to start onboarding."
                )

            # Discover and triage centers
            center_ids = self._discover_centers()
            if not center_ids:
                return "No centers are currently available for registration."

            triage_entries = self._triage_centers(center_ids)
            session.triage_entries = triage_entries
            session.chosen_center_id = triage_entries[0].center_id if triage_entries else None

            if not session.chosen_center_id:
                return "No centers could be ranked for your location."

            # Check if the initial message already contains intake fields
            intake_fields = self._parse_intake_fields(text)
            if intake_fields.get("blood_type"):
                # Process the intake immediately
                session.blood_type = intake_fields.get("blood_type")
                session.last_donation = intake_fields.get("last_donation")
                session.availability = intake_fields.get("availability")
                session.step = "submitting"
                
                # Submit to the chosen center
                intake_data = {
                    "blood_type": session.blood_type,
                    "last_donation": session.last_donation,
                    "availability": session.availability,
                }

                success, message, donor_id = self._submit_intake_to_center(
                    session.chosen_center_id or "",
                    intake_data,
                    now,
                )

                if success:
                    session.step = "confirming"
                    session.donor_id = donor_id
                    # Schedule appointment for tomorrow at 10 AM (demo simplification)
                    from datetime import timedelta

                    appointment_time = (
                        now + timedelta(days=1)
                    ).replace(hour=10, minute=0, second=0, microsecond=0)
                    session.appointment_time = appointment_time.isoformat()

                    confirmation = f"{message}\n\n"
                    confirmation += (
                        f"You are now registered and can be contacted for "
                        f"donation requests matching your blood type "
                        f"({session.blood_type.value})."
                    )
                    if session.availability:
                        confirmation += f"\nAvailability preference: {session.availability}"
                    confirmation += (
                        f"\n\nI've scheduled an appointment for you at "
                        f"{session.chosen_center_id} on {session.appointment_time}. "
                        f"Confirm donating 1 unit at {session.chosen_center_id} on "
                        f"{session.appointment_time}? (yes/no)"
                    )
                    return confirmation
                else:
                    session.step = "error"
                    session.error_message = message
                    return f"Registration failed: {message}\n\nPlease try again or contact support."

            # Build triage narration for multi-turn flow
            narration = triage_narration(triage_entries)
            narration.append(f"\nI recommend {session.chosen_center_id} (fastest ETA).")
            narration.append("\nTo complete registration, please provide:")
            narration.append("- Your blood type (e.g., O+, A-, AB+)")
            narration.append("- Your last donation date (e.g., 2024-01-10)")
            narration.append("- Your availability window (e.g., weekday mornings)")

            session.step = "collecting"
            return "\n".join(narration)

        # Collecting intake fields
        if session.step == "collecting":
            # Try to parse all fields from the message
            fields = self._parse_intake_fields(text)

            # Update session with parsed fields
            if "blood_type" in fields:
                session.blood_type = fields["blood_type"]
            if "last_donation" in fields:
                session.last_donation = fields["last_donation"]
            if "availability" in fields:
                session.availability = fields["availability"]

            # Check if we have all required fields
            if session.blood_type is None:
                return "Blood type is required. Please specify your blood type (e.g., O+, A-, AB+)."

            # We have the minimum required fields (blood type)
            # Last donation and availability are optional for MVP
            session.step = "submitting"

            # Submit to the chosen center
            intake_data = {
                "blood_type": session.blood_type,
                "last_donation": session.last_donation,
                "availability": session.availability,
            }

            success, message, donor_id = self._submit_intake_to_center(
                session.chosen_center_id or "",
                intake_data,
                now,
            )

            if success:
                session.step = "confirming"
                session.donor_id = donor_id
                # Schedule appointment for tomorrow at 10 AM (demo simplification)
                from datetime import timedelta

                appointment_time = (
                    now + timedelta(days=1)
                ).replace(hour=10, minute=0, second=0, microsecond=0)
                session.appointment_time = appointment_time.isoformat()

                confirmation = f"{message}\n\n"
                confirmation += (
                    f"You are now registered and can be contacted for "
                    f"donation requests matching your blood type "
                    f"({session.blood_type.value})."
                )
                if session.availability:
                    confirmation += f"\nAvailability preference: {session.availability}"
                confirmation += (
                    f"\n\nI've scheduled an appointment for you at "
                    f"{session.chosen_center_id} on {session.appointment_time}. "
                    f"Confirm donating 1 unit at {session.chosen_center_id} on "
                    f"{session.appointment_time}? (yes/no)"
                )
                return confirmation
            else:
                session.step = "error"
                session.error_message = message
                return f"Registration failed: {message}\n\nPlease try again or contact support."

        # Confirmation step (Issue 016)
        if session.step == "confirming":
            text_lower = text.lower().strip()
            if text_lower in ["yes", "y", "confirm", "ok"]:
                # User confirmed: send notifications
                narration_lines = self._send_notifications(
                    donor_id=session.donor_id or "",
                    center_id=session.chosen_center_id or "",
                    appointment_time=session.appointment_time or "",
                )
                session.step = "complete"
                confirmation = "Appointment confirmed!\n\n"
                confirmation += "\n".join(narration_lines)
                confirmation += (
                    f"\n\nYou are all set. You will receive reminders about your "
                    f"appointment at {session.chosen_center_id} on {session.appointment_time}."
                )
                return confirmation
            elif text_lower in ["no", "n", "cancel"]:
                # User declined: skip notifications but complete registration
                session.step = "complete"
                return (
                    "Registration complete (no notifications sent). "
                    "You can contact the center directly to schedule or reschedule."
                )
            else:
                return (
                    "Please confirm with 'yes' or 'no'. "
                    f"Confirm donating 1 unit at {session.chosen_center_id} on "
                    f"{session.appointment_time}? (yes/no)"
                )

        # Complete or error states
        if session.step == "complete":
            return "You are already registered. Thank you for your interest in donating blood!"

        if session.step == "error":
            # Allow retry from error state
            session.step = "start"
            return "Let's try again. Say 'I want to donate blood' to restart onboarding."

        return (
            "I'm the LifeLink Donor Personal Agent. "
            "Say 'I want to donate blood' to start onboarding."
        )