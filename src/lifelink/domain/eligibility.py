"""Deterministic donor eligibility rules.

Checks (in order) the 56-day whole-blood interval, active deferrals, ABO/Rh
compatibility, and availability/radius — returning explicit rejection reasons.
No LLM is used for any medical decision.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .compatibility import is_compatible
from .constants import WHOLE_BLOOD_INTERVAL_DAYS
from .models import BloodRequest, Donor


@dataclass(frozen=True)
class EligibilityResult:
    eligible: bool
    reasons: list[str] = field(default_factory=list)
    would_auto_accept: bool = False


# Stable reason codes so callers/tests can assert without matching prose.
REASON_INTERVAL = "interval_not_elapsed"
REASON_DEFERRAL = "active_deferral"
REASON_INCOMPATIBLE = "incompatible_blood_type"
REASON_UNAVAILABLE = "unavailable"
REASON_OUT_OF_RADIUS = "out_of_radius"


def check_eligibility(
    donor: Donor,
    request: BloodRequest,
    now: datetime,
    distance_miles: float = 0.0,
) -> EligibilityResult:
    """Evaluate whether ``donor`` may fulfill ``request`` as a fresh donation.

    All failing rules are collected so the caller sees every reason, not just the
    first. ``would_auto_accept`` is true only when eligible and the donor's stored
    auto-rules opt them in.
    """
    reasons: list[str] = []
    emergency = request.mode.value == "emergency"

    # 56-day whole-blood interval.
    if donor.last_donation is not None:
        days_since = (now - donor.last_donation).total_seconds() / 86400.0
        if days_since < WHOLE_BLOOD_INTERVAL_DAYS:
            reasons.append(REASON_INTERVAL)

    # Active deferrals block donation outright.
    if donor.deferrals:
        reasons.append(REASON_DEFERRAL)

    # ABO/Rh compatibility (donor -> recipient).
    if not is_compatible(donor.blood_type, request.blood_type, request.component):
        reasons.append(REASON_INCOMPATIBLE)

    # Availability — emergency opt-in can override normal availability.
    if not donor.available and not (emergency and donor.emergency_optin):
        reasons.append(REASON_UNAVAILABLE)

    # Radius.
    if distance_miles > donor.max_distance_miles:
        reasons.append(REASON_OUT_OF_RADIUS)

    eligible = not reasons
    return EligibilityResult(
        eligible=eligible,
        reasons=reasons,
        would_auto_accept=eligible and donor.auto_accept,
    )
