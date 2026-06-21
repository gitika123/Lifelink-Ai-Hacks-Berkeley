"""Shared decision core for the networked, agentic blood-procurement flow.

This is the single brain behind BOTH demo modes:

* **Local / direct mode** — :func:`run_local_flow` chains every hop in-process
  and prints the conversation, so the whole Hospital -> Discovery -> Center ->
  Donor exchange resolves with NO network (fast, deterministic, testable).
* **Networked mode (Agentverse)** — the uAgents Chat-Protocol handlers call the
  same ``NetworkedFlow`` hop methods and send the resulting message to the next
  agent's address (from the seed-derived address book). Same decisions, same
  payloads — the only difference is the transport.

Each hop returns a :class:`Hop` carrying the human-readable chat text plus the
machine-readable ``payload`` that the chat codec embeds as a ``lifelink-json``
block. The decisions are agentic where it matters (centers/donors run their LLM
personas) but every number stays grounded in deterministic tools (inventory,
compatibility, eligibility, offer selection) so nothing is hallucinated.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone

from lifelink.agent_messages import (
    DiscoverCentersMessage,
    DonorRequestMessage,
)
from lifelink.domain.compatibility import compatible_donor_types
from lifelink.domain.enums import BloodType, Component, OrderMode
from lifelink.domain.models import BloodRequest
from lifelink.domain.normalization import normalize_request
from lifelink.persistence.repositories import LifeLinkRepositories

from .center_agent import CenterAgent
from .discovery_agent import DiscoveryAgent
from .donor_agent import DonorAgentWrapper
from .negotiation_protocol import run_negotiation_in_process

# Role labels used as the ``frm``/``to`` of a Hop. Center/donor roles are
# suffixed with their instance id (e.g. "center-1", "donor-1").
ROLE_USER = "user"
ROLE_HOSPITAL = "hospital"
ROLE_DISCOVERY = "discovery"


@dataclass
class Hop:
    """One chat message in the flow, from one role to another.

    ``payload`` is the structured intent embedded as a ``lifelink-json`` block;
    ``text`` is the natural-language line a human sees in the Agentverse chat.
    """

    frm: str
    to: str
    text: str
    payload: dict = field(default_factory=dict)


@dataclass
class FlowResult:
    """Outcome of a full local run: the conversation plus key decisions."""

    order_id: str
    hops: list[Hop] = field(default_factory=list)
    recommended_center: str | None = None
    chosen_donor: str | None = None
    donor_accepted: bool = False


class NetworkedFlow:
    """Per-hop decision core shared by the local driver and the uAgents handlers."""

    def __init__(self, repos: LifeLinkRepositories, now: datetime | None = None) -> None:
        self.repos = repos
        self.now = now or datetime.now(timezone.utc)
        self._discovery = DiscoveryAgent(repos)

    def request_from_payload(self, payload: dict) -> BloodRequest:
        """Rebuild a ``BloodRequest`` from a chat payload's absolute fields.

        Downstream agents (Discovery/Center/Donor) reconstruct the request from
        the payload rather than re-parsing free text, so every hop agrees on the
        same blood type, units, and absolute deadline regardless of clock drift.
        """
        deadline = datetime.fromisoformat(payload["deadline_iso"])
        return BloodRequest(
            hospital_id=str(payload.get("hospital_id", "")),
            blood_type=BloodType(payload["blood_type"]),
            component=Component.WHOLE,
            units_needed=int(payload["units_needed"]),
            deadline=deadline,
            mode=OrderMode(payload.get("mode", "normal")),
        )

    # ------------------------------------------------------------------ #
    # Hop 1: Hospital intake -> RFQ to Discovery (with the compatible pool)
    # ------------------------------------------------------------------ #
    def hospital_intake(
        self, raw_request: str | dict, hospital_id: str = "hosp-1"
    ) -> tuple[BloodRequest, Hop]:
        """Normalize the clinician request and open the flow with a Discovery RFQ.

        The "pool call" is grounded in :func:`compatible_donor_types` — the ABO/Rh
        matrix decides which donor types can serve this recipient, never an LLM.
        """
        request = normalize_request(raw_request, self.now, hospital_id)
        pool = sorted(t.value for t in compatible_donor_types(request.blood_type))
        # Suffix the order id with a short hash of the request so distinct
        # requests (e.g. 8u vs 4u) don't collide on a fixed demo clock, while
        # an identical request stays deterministic.
        sig = f"{request.units_needed}-{request.blood_type.value}-{request.deadline.isoformat()}"
        suffix = hashlib.sha1(sig.encode()).hexdigest()[:6]
        order_id = f"ORD-{hospital_id}-{int(self.now.timestamp())}-{suffix}"
        slack_h = round(request.slack_hours(self.now), 1)
        payload = {
            "intent": "rfq",
            "order_id": order_id,
            "hospital_id": hospital_id,
            "blood_type": request.blood_type.value,
            "compatible_pool": pool,
            "units_needed": request.units_needed,
            "deadline_iso": request.deadline.isoformat(),
            "mode": request.mode.value,
        }
        text = (
            f"Hospital {hospital_id}: we need {request.units_needed} units of "
            f"{request.blood_type.value} within {slack_h}h ({request.mode.value}). "
            f"Compatible donor pool is {pool}. Discovery, which centers can serve this?"
        )
        return request, Hop(ROLE_HOSPITAL, ROLE_DISCOVERY, text, payload)

    # ------------------------------------------------------------------ #
    # Hop 2: Discovery ranks the centers and recommends the winner
    # ------------------------------------------------------------------ #
    def discovery_rank(self, request: BloodRequest, rfq: dict) -> tuple[str | None, Hop]:
        """Discover candidate centers, run the grounded negotiation, recommend #1."""
        order_id = rfq.get("order_id", "")
        discover = self._discovery.handle_discover(
            DiscoverCentersMessage(
                order_id=order_id, blood_type=request.blood_type.value, mode=request.mode.value
            )
        )
        outcome = run_negotiation_in_process(
            self.repos, request, self.now, discover.center_ids, order_id
        )
        result = outcome.result
        recommended = result.chosen.center_id if result.chosen else None

        ranked = [
            {
                "center_id": o.center_id,
                "price_per_unit": o.price_per_unit,
                "eta_minutes": o.eta_minutes,
                "sla_tier": o.sla_tier,
                "units_available": o.units_available,
            }
            for o in result.ranked
        ]
        payload = {
            "intent": "discovery_result",
            "order_id": order_id,
            "recommended_center": recommended,
            "ranked": ranked,
            "rejected": list(result.rejected_center_ids),
            "reason": result.reason,
        }
        if recommended:
            best = result.chosen
            text = (
                f"Discovery: I evaluated {len(discover.center_ids)} centers. "
                f"{recommended} is the rational choice — ${best.price_per_unit}/u, "
                f"ETA {best.eta_minutes}min, {best.units_available}u available, "
                f"meeting the deadline. I recommend {recommended}."
            )
        else:
            text = (
                f"Discovery: I evaluated {len(discover.center_ids)} centers but none "
                f"can meet this request ({result.reason})."
            )
        return recommended, Hop(ROLE_DISCOVERY, ROLE_HOSPITAL, text, payload)

    # ------------------------------------------------------------------ #
    # Hop 3: Hospital places the order with the recommended center
    # ------------------------------------------------------------------ #
    def hospital_place_order(
        self, request: BloodRequest, rfq: dict, recommended_center: str
    ) -> Hop:
        """Hospital confirms and sends the order to the chosen center."""
        payload = {
            "intent": "order",
            "order_id": rfq.get("order_id", ""),
            "hospital_id": rfq.get("hospital_id", ""),
            "center_id": recommended_center,
            "blood_type": request.blood_type.value,
            "units_needed": request.units_needed,
            "deadline_iso": request.deadline.isoformat(),
        }
        text = (
            f"Hospital {rfq.get('hospital_id', '')}: confirmed - placing the order for "
            f"{request.units_needed}u {request.blood_type.value} with {recommended_center}."
        )
        return Hop(ROLE_HOSPITAL, recommended_center, text, payload)

    # ------------------------------------------------------------------ #
    # Hop 4: Center fulfils from stock and invites a donor to replenish
    # ------------------------------------------------------------------ #
    def center_plan_replenishment(
        self, request: BloodRequest, order: dict, center_id: str
    ) -> tuple[str | None, Hop | None]:
        """Center fulfils the order and picks an eligible donor to replenish.

        Donor selection is grounded: only a compatible, medically-eligible donor
        is invited (via the same ``_has_eligible_donor`` rule the allocator uses).
        Returns ``(donor_id, hop_to_donor)`` or ``(None, None)`` when no donor.
        """
        from lifelink.orchestrator.center_offers import _has_eligible_donor

        center = self.repos.centers.get(center_id)
        donor = None
        if center is not None:
            _, donor = _has_eligible_donor(self.repos, center, request, self.now)

        if donor is None:
            return None, None

        payload = {
            "intent": "donation_request",
            "order_id": order.get("order_id", ""),
            "center_id": center_id,
            "donor_id": donor.id,
            "blood_type": request.blood_type.value,
            "units_needed": request.units_needed,
            "deadline_iso": request.deadline.isoformat(),
            "now_iso": self.now.isoformat(),
        }
        text = (
            f"{center_id}: order accepted - fulfilling {request.units_needed}u "
            f"{request.blood_type.value} from tested stock. To replenish, "
            f"{donor.id}, can you come donate before the deadline?"
        )
        return donor.id, Hop(center_id, donor.id, text, payload)

    # ------------------------------------------------------------------ #
    # Hop 5: Donor decides (agentic accept/decline, grounded eligibility)
    # ------------------------------------------------------------------ #
    def donor_decide(self, donation: dict, donor_id: str) -> tuple[bool, Hop]:
        """Donor's personal agent decides accept/decline and replies to the center."""
        center_id = donation.get("center_id", "")
        wrapper = DonorAgentWrapper(donor_id, center_id, self.repos)
        resp = wrapper.handle_donor_request(
            DonorRequestMessage(
                order_id=donation.get("order_id", ""),
                donor_id=donor_id,
                center_id=center_id,
                blood_type=donation.get("blood_type", ""),
                units_needed=int(donation.get("units_needed", 0)),
                deadline_iso=donation.get("deadline_iso", ""),
                now_iso=donation.get("now_iso", ""),
            )
        )
        accepted = bool(resp.auto_accepted)
        payload = {
            "intent": "donation_response",
            "order_id": donation.get("order_id", ""),
            "donor_id": donor_id,
            "center_id": center_id,
            "eligible": bool(resp.eligible),
            "accepted": accepted,
            "reasons": list(resp.reasons),
        }
        if accepted:
            text = f"{donor_id}: yes — I'll donate. Booking my slot now."
        elif resp.eligible:
            text = f"{donor_id}: I'm eligible but declining this time ({', '.join(resp.reasons)})."
        else:
            text = f"{donor_id}: I can't donate — not eligible ({', '.join(resp.reasons)})."
        return accepted, Hop(donor_id, center_id, text, payload)


def run_local_flow(
    repos: LifeLinkRepositories,
    raw_request: str | dict,
    now: datetime | None = None,
    hospital_id: str = "hosp-1",
) -> FlowResult:
    """Run the entire flow in-process and return the full conversation + result.

    This is the "direct resolution" path: every hop is computed locally with no
    network. The Agentverse handlers reuse the exact same ``NetworkedFlow`` hop
    methods, so the live flow behaves identically.
    """
    flow = NetworkedFlow(repos, now)
    request, h1 = flow.hospital_intake(raw_request, hospital_id)
    result = FlowResult(order_id=h1.payload["order_id"], hops=[h1])

    recommended, h2 = flow.discovery_rank(request, h1.payload)
    result.hops.append(h2)
    result.recommended_center = recommended
    if not recommended:
        return result

    h3 = flow.hospital_place_order(request, h1.payload, recommended)
    result.hops.append(h3)

    donor_id, h4 = flow.center_plan_replenishment(request, h3.payload, recommended)
    if h4 is None:
        return result
    result.hops.append(h4)
    result.chosen_donor = donor_id

    accepted, h5 = flow.donor_decide(h4.payload, donor_id)
    result.hops.append(h5)
    result.donor_accepted = accepted
    return result
