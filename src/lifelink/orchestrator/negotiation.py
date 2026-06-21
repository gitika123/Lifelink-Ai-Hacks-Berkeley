"""Rule-based networked negotiation between the Orchestrator and Center Agents.

Issue 011 converts the Hospital↔Center hop from an in-process method call into
genuine uAgent-to-uAgent messaging (``RequestForQuote → Offer → Accept/Reject``).
This module owns the **deterministic selection rule** that picks the winning
offer(s) from the Offers collected over the bus. It is deliberately LLM-free and
fully deterministic so the demo is reproducible and unit-testable.

Selection rule (documented)
----------------------------
The rule mirrors the existing in-process allocation policy
(``lifelink.domain.allocation``) so the networked negotiation and the
authoritative allocation agree on the chosen center.

Normal mode
~~~~~~~~~~~
1. **Feasibility filter** — keep only offers whose ETA (in hours) fits within the
   request's deadline slack: ``eta_hours <= slack_hours``. Non-tested "fresh"
   offers are only feasible when the slack also covers the testing lead time +
   safety buffer (``TESTING_LEAD_HOURS + SAFETY_BUFFER_HOURS``); otherwise they
   are dropped (fresh donation cannot meet a tight deadline).
2. **Rank by price** — sort survivors ascending by ``price_per_unit``.
3. **Tie-break by ETA** — equal price breaks ties by shorter ETA (minutes).
4. **Tie-break by SLA tier** — prefer the cheaper Normal tier over Quick when
   equal (lexicographic on the tier value, Normal < Quick).
5. **Final tie-break by center_id** — deterministic last resort.

The single best offer is the chosen center/SKU. Greedy multi-center filling (as
in ``allocate_normal``) is performed by the authoritative allocation; this
negotiation phase selects the **winning center** to narrate and accept over the
bus, and rejects the rest.

Emergency mode
~~~~~~~~~~~~~~
1. Keep only pre-tested Quick-SLA offers with available units.
2. Rank by ETA ascending (fastest-first); price is ignored.
3. Tie-break by price, then center_id.

The result is a :class:`NegotiationResult` carrying the ranked offers and the
chosen offer. The Orchestrator sends ``AcceptOffer`` to the chosen center and
``RejectOffer`` to the others.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from lifelink.agent_messages import Offer
from lifelink.domain.constants import SAFETY_BUFFER_HOURS, TESTING_LEAD_HOURS
from lifelink.domain.enums import OrderMode, SLATier
from lifelink.domain.models import BloodRequest

# Normal-mode ETA is sent on the wire in minutes; convert to hours for the
# feasibility check against the request's deadline slack.
_MINUTES_PER_HOUR = 60.0


@dataclass(frozen=True)
class NegotiationResult:
    """Outcome of a rule-based negotiation over collected Center Offers.

    ``ranked`` is the full list of feasible offers sorted by the selection rule
    (best first). ``chosen`` is ``ranked[0]`` when at least one feasible offer
    exists, otherwise ``None``. ``rejected`` lists the center_ids that were not
    chosen (so the Orchestrator can send ``RejectOffer`` to each).
    """

    order_id: str
    offers: list[Offer] = field(default_factory=list)
    ranked: list[Offer] = field(default_factory=list)
    chosen: Offer | None = None
    rejected_center_ids: list[str] = field(default_factory=list)
    mode: str = "normal"
    reason: str | None = None

    @property
    def has_offers(self) -> bool:
        return self.chosen is not None


def _eta_hours(offer: Offer) -> float:
    return offer.eta_minutes / _MINUTES_PER_HOUR


def _fresh_feasible(offer: Offer, slack_hours: float) -> bool:
    """A fresh (untested) offer is feasible only with enough testing slack."""
    if offer.tested:
        return True
    return slack_hours >= TESTING_LEAD_HOURS + _eta_hours(offer) + SAFETY_BUFFER_HOURS


def select_offers(
    request: BloodRequest,
    offers: list[Offer],
    now: datetime,
    order_id: str = "",
) -> NegotiationResult:
    """Apply the deterministic selection rule to a batch of Center Offers.

    Parameters
    ----------
    request
        The normalized blood request (carries mode, deadline, units).
    offers
        All Offers collected from the Centers over the bus for this order.
    now
        Reference timestamp for the deadline-slack computation.
    order_id
        Optional order id to stamp on the result (defaults to the order_id
        carried on the offers, or "" when none).

    Returns
    -------
    NegotiationResult
        Ranked feasible offers + the chosen offer. When no offer is feasible the
        result carries ``chosen=None`` and a ``reason``.
    """
    if not order_id:
        order_id = next((o.order_id for o in offers if o.order_id), "")
    slack = request.slack_hours(now)
    is_emergency = request.mode is OrderMode.EMERGENCY

    if is_emergency:
        feasible = [
            o for o in offers
            if o.sla_tier == SLATier.QUICK.value
            and o.tested
            and o.units_available > 0
        ]
        feasible.sort(key=lambda o: (o.eta_minutes, o.price_per_unit, o.center_id))
        reason = "no pre-tested Quick-SLA offers available" if not feasible else None
    else:
        feasible: list[Offer] = []
        for o in offers:
            if o.units_available <= 0:
                continue
            if _eta_hours(o) > slack:
                continue
            if not _fresh_feasible(o, slack):
                continue
            feasible.append(o)
        feasible.sort(
            key=lambda o: (
                o.price_per_unit,
                o.eta_minutes,
                o.sla_tier,
                o.center_id,
            )
        )
        reason = "no feasible offers within the deadline" if not feasible else None

    chosen = feasible[0] if feasible else None
    chosen_center = chosen.center_id if chosen else None
    rejected = [o.center_id for o in feasible if o.center_id != chosen_center]
    # Preserve order, dedupe.
    seen: set[str] = set()
    rejected_center_ids: list[str] = []
    for cid in rejected:
        if cid not in seen:
            seen.add(cid)
            rejected_center_ids.append(cid)

    return NegotiationResult(
        order_id=order_id,
        offers=list(offers),
        ranked=feasible,
        chosen=chosen,
        rejected_center_ids=rejected_center_ids,
        mode=request.mode.value,
        reason=reason,
    )
