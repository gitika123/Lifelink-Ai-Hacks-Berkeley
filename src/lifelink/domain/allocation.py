"""SLA allocation logic: Normal (two-stage) and Emergency (QSLA).

Normal SLA
----------
Stage 1 — feasibility: keep only centers whose delivery ETA <= deadline.
Stage 2 — optimize: among survivors, allocate cheapest-first until filled.

Stock preservation: for a unit with enough slack
(``deadline >= TESTING_LEAD + delivery + SAFETY_BUFFER``) and an eligible donor,
prefer a FRESH donation and RESERVE an equal qty of that center's tested stock as
a fallback hedge. Otherwise consume TESTED STOCK.

Emergency QSLA
--------------
Pre-tested on-hand stock only, sorted fastest-first by Quick SLA ETA, price
ignored. Partial fulfillment is allowed; unfilled units are escalated. Fresh
donation is never used for emergencies.
"""

from __future__ import annotations

from datetime import datetime

from .constants import SAFETY_BUFFER_HOURS, TESTING_LEAD_HOURS
from .enums import AllocationSource, SLATier
from .models import (
    AllocationLine,
    BloodRequest,
    CenterCandidate,
    EmergencyAllocationResult,
    NormalAllocationResult,
    ReserveHedge,
)


def _fresh_horizon_ok(slack_hours: float, delivery_hours: float) -> bool:
    return slack_hours >= TESTING_LEAD_HOURS + delivery_hours + SAFETY_BUFFER_HOURS


def allocate_normal(
    request: BloodRequest,
    candidates: list[CenterCandidate],
    now: datetime,
) -> NormalAllocationResult:
    """Allocate a normal-mode order with feasibility filtering + cheapest-first.

    Per unit, prefer fresh donation (with an equal tested-stock reserve hedge)
    when the deadline supports testing lead + delivery + safety buffer and the
    center has an eligible donor; otherwise use tested stock.
    """
    slack = request.slack_hours(now)

    # Stage 1 — feasibility: ETA must meet the deadline.
    feasible = [c for c in candidates if c.normal_eta_hours <= slack]

    # Stage 2 — optimize: cheapest first. Fresh-eligible centers are priced by
    # their fresh price; otherwise their normal stock price.
    def sort_key(c: CenterCandidate) -> tuple[float, str]:
        fresh_ok = _fresh_horizon_ok(slack, c.normal_eta_hours) and c.has_eligible_donor
        price = c.fresh_price() if fresh_ok else c.normal_price_per_unit
        return (price, c.center_id)

    feasible.sort(key=sort_key)

    remaining = request.units_needed
    lines: list[AllocationLine] = []
    reserves: list[ReserveHedge] = []

    for c in feasible:
        if remaining <= 0:
            break

        fresh_ok = _fresh_horizon_ok(slack, c.normal_eta_hours) and c.has_eligible_donor
        if fresh_ok:
            # Fresh units are bounded by tested stock because each fresh unit
            # reserves an equal tested unit as a fallback hedge.
            take = min(remaining, c.normal_units_available)
            if take <= 0:
                continue
            lines.append(
                AllocationLine(
                    center_id=c.center_id,
                    units=take,
                    sla_tier=SLATier.NORMAL,
                    source=AllocationSource.FRESH,
                    price_per_unit=c.fresh_price(),
                    eta_hours=c.normal_eta_hours,
                )
            )
            reserves.append(
                ReserveHedge(center_id=c.center_id, units=take, for_order_id=None)
            )
            remaining -= take
        else:
            take = min(remaining, c.normal_units_available)
            if take <= 0:
                continue
            lines.append(
                AllocationLine(
                    center_id=c.center_id,
                    units=take,
                    sla_tier=SLATier.NORMAL,
                    source=AllocationSource.STOCK,
                    price_per_unit=c.normal_price_per_unit,
                    eta_hours=c.normal_eta_hours,
                )
            )
            remaining -= take

    filled = request.units_needed - remaining
    return NormalAllocationResult(
        lines=lines,
        reserves=reserves,
        units_filled=filled,
        units_unfilled=max(remaining, 0),
    )


def allocate_emergency(
    request: BloodRequest,
    candidates: list[CenterCandidate],
) -> EmergencyAllocationResult:
    """Allocate an emergency order: fastest-first, pre-tested stock only.

    Price is ignored. Centers are sorted by Quick SLA ETA ascending and greedily
    allocated until filled. Any shortfall is escalated. Fresh donation is never
    used.
    """
    available = [c for c in candidates if c.quick_units_available > 0]
    available.sort(key=lambda c: (c.quick_eta_minutes, c.center_id))

    remaining = request.units_needed
    lines: list[AllocationLine] = []

    for c in available:
        if remaining <= 0:
            break
        take = min(remaining, c.quick_units_available)
        lines.append(
            AllocationLine(
                center_id=c.center_id,
                units=take,
                sla_tier=SLATier.QUICK,
                source=AllocationSource.STOCK,
                price_per_unit=c.quick_price_per_unit,
                eta_hours=c.quick_eta_minutes / 60.0,
            )
        )
        remaining -= take

    filled = request.units_needed - remaining
    return EmergencyAllocationResult(
        lines=lines,
        units_filled=filled,
        units_escalated=max(remaining, 0),
    )
