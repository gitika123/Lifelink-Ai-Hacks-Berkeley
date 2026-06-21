"""Donor Personal Agent — local stub for the MVP.

In the full system each Donor Personal Agent runs as a uAgent on the local
machine. For Issue 003 we provide a deterministic interface that checks
eligibility, applies auto-accept rules, and writes mocked booking/notification
records to the repository layer — exactly what the live agent will do, minus
the network transport.

The agent never pays donors and never participates in same-day emergencies.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lifelink.domain.eligibility import EligibilityResult, check_eligibility
from lifelink.domain.models import BloodRequest, Donor, Notification
from lifelink.persistence.repositories import LifeLinkRepositories


@dataclass(frozen=True)
class DonorDecision:
    """Result of asking a Donor Personal Agent to accept a fresh-donation request."""

    donor_id: str
    center_id: str
    eligible: bool
    auto_accepted: bool
    reasons: list[str] = field(default_factory=list)
    notification_id: str | None = None


class DonorPersonalAgent:
    """Local stub representing one donor's personal agent."""

    def __init__(self, donor: Donor, center_id: str) -> None:
        self._donor = donor
        self._center_id = center_id

    @property
    def donor_id(self) -> str:
        return self._donor.id

    def evaluate(
        self,
        request: BloodRequest,
        now,
        distance_miles: float = 0.0,
    ) -> EligibilityResult:
        """Run deterministic eligibility checks for this donor."""
        return check_eligibility(self._donor, request, now, distance_miles)

    def request_accept(
        self,
        request: BloodRequest,
        order_id: str,
        now,
        repos: LifeLinkRepositories,
        distance_miles: float = 0.0,
    ) -> DonorDecision:
        """Ask the donor agent to accept a fresh-donation invite.

        If eligible and auto-accept is enabled, writes a mocked calendar booking
        and a mocked notification record to the repository layer.
        """
        result = self.evaluate(request, now, distance_miles)

        if not result.eligible:
            return DonorDecision(
                donor_id=self._donor.id,
                center_id=self._center_id,
                eligible=False,
                auto_accepted=False,
                reasons=list(result.reasons),
            )

        auto = result.would_auto_accept
        notification_id: str | None = None

        if auto:
            ts = now.isoformat()
            # Mocked calendar booking.
            cal = Notification(
                id=f"notif-cal-{order_id}-{self._donor.id}",
                donor_id=self._donor.id,
                type="mocked_calendar",
                payload={
                    "order_id": order_id,
                    "center_id": self._center_id,
                    "slot": ts,
                },
                timestamp=ts,
            )
            repos.notifications.replace(cal)

            # Mocked donor notification.
            notif = Notification(
                id=f"notif-msg-{order_id}-{self._donor.id}",
                donor_id=self._donor.id,
                type="mocked_notification",
                payload={
                    "order_id": order_id,
                    "center_id": self._center_id,
                    "message": "Fresh donation request auto-accepted.",
                },
                timestamp=ts,
            )
            repos.notifications.replace(notif)
            notification_id = notif.id

        return DonorDecision(
            donor_id=self._donor.id,
            center_id=self._center_id,
            eligible=True,
            auto_accepted=auto,
            reasons=[],
            notification_id=notification_id,
        )


def find_eligible_donor_for_center(
    repos: LifeLinkRepositories,
    center_id: str,
    request: BloodRequest,
    now,
) -> tuple[DonorPersonalAgent | None, list[DonorDecision]]:
    """Find the first eligible donor for a center and return their agent + all decisions."""
    center = repos.centers.get(center_id)
    if center is None:
        return None, []

    decisions: list[DonorDecision] = []
    for donor_id in center.donor_ids:
        donor = repos.donors.get(donor_id)
        if donor is None:
            continue
        agent = DonorPersonalAgent(donor, center_id)
        result = agent.evaluate(request, now)
        if result.eligible:
            return agent, decisions
        decisions.append(
            DonorDecision(
                donor_id=donor.id,
                center_id=center_id,
                eligible=False,
                auto_accepted=False,
                reasons=list(result.reasons),
            )
        )

    return None, decisions
