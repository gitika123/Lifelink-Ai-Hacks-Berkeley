"""Issue 015 — genuine uAgent-to-uAgent intake protocol over the bus.

This module wires the ``DonorIntakeSubmission → DonorRegistered/IntakeRejected``
intake exchange between the Donor Personal Agent and the hosted Center agents
as real uAgents messaging (a ``uagents.Protocol`` registered with
``publish_manifest=True`` so it is Almanac-discoverable).

Two ways to run the intake:

1. **Networked (real bus)** — the Donor Agent sends ``DonorIntakeSubmission``
   via ``ctx.send`` to the chosen Center agent, which validates eligibility,
   persists the donor record, and replies with ``DonorRegistered`` or
   ``IntakeRejected``. This is the genuine multi-agent path required by the issue.
2. **Local fallback** — the Donor Agent calls the Center agent's intake logic
   directly in-process (same narration contract). The DonorOnboardingAgent uses
   this when hosted messaging is unavailable so the demo never hard-fails.

If ``uagents`` is not installed, importing this module raises ``ImportError`` —
the direct-mode demo and the unit test suite never import it.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

try:
    from uagents import Context, Protocol
    HAS_UAGENTS = True
except ImportError:  # pragma: no cover - exercised only without uagents
    HAS_UAGENTS = False
    Context = None  # type: ignore[assignment,misc]
    Protocol = None  # type: ignore[assignment,misc]

from lifelink.agent_messages import (
    DonorIntakeSubmission,
    DonorRegistered,
    IntakeRejected,
)
from lifelink.domain.enums import BloodType
from lifelink.domain.models import Donor
from lifelink.persistence.repositories import LifeLinkRepositories

from .center_agent import CenterAgent
from .shared import agent_log

if TYPE_CHECKING:
    pass


INTAKE_PROTOCOL_NAME = "lifelink-donor-intake"


def _check_uagents() -> None:
    if not HAS_UAGENTS:
        raise ImportError(
            "uagents is not installed. Install with: pip install uagents\n"
            "Or use the in-process fallback (DonorOnboardingAgent._submit_intake_to_center)."
        )


# --------------------------------------------------------------------------- #
# Center-side intake Protocol (Almanac-registered via publish_manifest)
# --------------------------------------------------------------------------- #


def build_center_intake_protocol(center: CenterAgent) -> Protocol:
    """Build the uAgents intake Protocol for one Center agent.

    Handlers:
    - ``DonorIntakeSubmission`` → validates eligibility basics, persists a new
      ``Donor`` record associated with that center, and replies with
      ``DonorRegistered`` or ``IntakeRejected``.

    The protocol is registered with ``publish_manifest=True`` when included on a
    hosted agent so the intake schemas are Almanac-discoverable.
    """
    _check_uagents()
    from .uagents_models import (
        DonorIntakeSubmissionModel,
        donor_intake_submission_from_model,
        donor_registered_to_model,
        intake_rejected_to_model,
    )

    proto = Protocol(name=INTAKE_PROTOCOL_NAME, version="0.1.0")

    @proto.on_message(DonorIntakeSubmissionModel)
    async def _on_intake_submission(
        ctx: Context, sender: str, msg: DonorIntakeSubmissionModel
    ) -> None:
        submission = donor_intake_submission_from_model(msg)
        ctx.logger.info(
            f"Center {center.center_id} received intake submission: "
            f"blood_type={submission.donor_blood_type} session={submission.session_id}"
        )

        # Validate and process the intake
        success, message, donor_id = _process_intake_submission(
            center,
            submission,
            center._repos,
        )

        if success:
            # Send confirmation
            response = DonorRegistered(
                session_id=submission.session_id,
                donor_id=donor_id or "",
                center_id=center.center_id,
                message=message,
            )
            await ctx.send(sender, donor_registered_to_model(response))
            agent_log(center.name, f"Intake registered: donor_id={donor_id}")
        else:
            # Send rejection
            response = IntakeRejected(
                session_id=submission.session_id,
                reason=message,
                details=None,
            )
            await ctx.send(sender, intake_rejected_to_model(response))
            agent_log(center.name, f"Intake rejected: reason={message}")

    return proto


def _process_intake_submission(
    center: CenterAgent,
    submission: DonorIntakeSubmission,
    repos: LifeLinkRepositories,
) -> tuple[bool, str, str | None]:
    """Process a donor intake submission and persist the donor record.

    Returns (success, message, donor_id). This is the shared logic used by both
    the networked protocol handler and the in-process fallback.
    """
    try:
        # Validate blood type
        try:
            blood_type = BloodType(submission.donor_blood_type)
        except ValueError:
            return False, f"Invalid blood type: {submission.donor_blood_type}", None

        # Parse last donation date
        last_donation = None
        if submission.last_donation_date:
            try:
                last_donation = datetime.fromisoformat(submission.last_donation_date)
            except ValueError:
                # Try US format
                try:
                    month, day, year = map(int, submission.last_donation_date.split("/"))
                    last_donation = datetime(year, month, day)
                except (ValueError, AttributeError):
                    pass

        # Generate a human-readable donor ID (Issue 008)
        center_code = center.center_id.upper().replace("-", "")[:4]
        donor_id = (
            f"DNR-{center_code}-{datetime.now().strftime('%Y%m%d')}-"
            f"{len(repos.donors.list()) + 1:04d}"
        )

        # Create the Donor record
        donor = Donor(
            id=donor_id,
            blood_type=blood_type,
            last_donation=last_donation,
            available=True,
            auto_accept=True,
        )

        # Persist the donor
        repos.donors.replace(donor)

        # Add donor ID to the center
        center_record = repos.centers.get(center.center_id)
        if center_record is not None:
            updated_donor_ids = list(center_record.donor_ids)
            if donor_id not in updated_donor_ids:
                updated_donor_ids.append(donor_id)
                from lifelink.domain.models import Center
                updated_center = Center(
                    id=center_record.id,
                    name=center_record.name,
                    location=center_record.location,
                    donor_ids=updated_donor_ids,
                    merchant_config=center_record.merchant_config,
                    sla_config=center_record.sla_config,
                    lat=center_record.lat,
                    lng=center_record.lng,
                )
                repos.centers.replace(updated_center)

        return True, f"Successfully registered as donor {donor_id} at {center.center_id}", donor_id

    except Exception as e:
        agent_log(center.name, f"Intake processing error: {e}")
        return False, f"Registration failed: {str(e)}", None


def run_intake_in_process(
    center: CenterAgent,
    submission: DonorIntakeSubmission,
) -> tuple[bool, str, str | None]:
    """In-process fallback for donor intake (same contract as the networked path).

    The DonorOnboardingAgent calls this when hosted messaging is unavailable so
    the demo never hard-fails. Returns the same (success, message, donor_id) tuple
    as the networked handler.
    """
    return _process_intake_submission(center, submission, center._repos)