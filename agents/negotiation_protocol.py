"""Issue 011 — genuine uAgent-to-uAgent negotiation protocol over the bus.

This module wires the ``RequestForQuote → Offer → (CounterOffer) → Accept/Reject``
negotiation between the Orchestrator/Hospital and the hosted Center agents as
real uAgents messaging (a ``uagents.Protocol`` registered with
``publish_manifest=True`` so it is Almanac-discoverable), plus a bus runner that
performs the full round-trip over a local ``Bureau``.

Two ways to run the negotiation:

1. **Networked (real bus)** — :func:`run_negotiation_over_bus` spins a one-shot
   ``Bureau`` with the Center agents + a negotiator agent in a background
   thread. The negotiator broadcasts ``RequestForQuote`` messages via
   ``ctx.send``, collects ``Offer`` replies, runs the deterministic
   :func:`lifelink.orchestrator.negotiation.select_offers` rule, then sends
   ``AcceptOffer`` to the chosen center and ``RejectOffer`` to the rest. This is
   the genuine multi-agent path required by the issue.
2. **Local fallback** — :func:`run_negotiation_in_process` calls the Center
   agents' offer logic directly in-process (same narration contract). The
   Orchestrator uses this when hosted messaging is unavailable or unstable so
   the demo never hard-fails. See ``OrchestratorAgent.run_negotiation_phase``.

If ``uagents`` is not installed, importing this module raises ``ImportError`` —
the direct-mode demo and the unit test suite never import it.
"""

from __future__ import annotations

import socket
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

try:
    from uagents import Agent, Bureau, Context, Protocol

    HAS_UAGENTS = True
except ImportError:  # pragma: no cover - exercised only without uagents
    HAS_UAGENTS = False
    Agent = None  # type: ignore[assignment,misc]
    Bureau = None  # type: ignore[assignment,misc]
    Context = None  # type: ignore[assignment,misc]
    Protocol = None  # type: ignore[assignment,misc]

from lifelink.agent_messages import (
    AcceptOffer,
    Offer,
    OfferAck,
    RejectOffer,
    RequestForQuote,
)
from lifelink.domain.enums import SLATier
from lifelink.domain.models import BloodRequest
from lifelink.orchestrator.negotiation import NegotiationResult, select_offers
from lifelink.persistence.repositories import LifeLinkRepositories

from .center_agent import CenterAgent
from .config import agent_seed

if TYPE_CHECKING:
    pass


NEGOTIATION_PROTOCOL_NAME = "lifelink-negotiation"


def _check_uagents() -> None:
    if not HAS_UAGENTS:
        raise ImportError(
            "uagents is not installed. Install with: pip install uagents\n"
            "Or use the in-process fallback (OrchestratorAgent.run_negotiation_phase)."
        )


# --------------------------------------------------------------------------- #
# Offer building (shared by the networked handler and the in-process fallback)
# --------------------------------------------------------------------------- #


def _inventory_snapshot(repos: LifeLinkRepositories, center_id: str) -> list[dict]:
    inventory = repos.inventory.list({"owner_id": center_id})
    return [
        {
            "id": u.id,
            "blood_type": u.blood_type.value,
            "units": u.units,
            "state": u.state.value,
            "tested": u.tested,
        }
        for u in inventory
    ]


def build_offers_for_rfq(center: CenterAgent, rfq: RequestForQuote) -> list[Offer]:
    """Build a list of ``Offer`` messages for an RFQ from a CenterAgent.

    Reuses :meth:`CenterAgent.handle_offer_request` so the networked offers match
    the in-process offer SKUs exactly (same pricing/ETA/SLA config).
    """
    from lifelink.agent_messages import OfferRequestMessage

    resp = center.handle_offer_request(
        OfferRequestMessage(
            order_id=rfq.order_id,
            center_id=rfq.center_id,
            blood_type=rfq.blood_type,
            units_needed=rfq.units_needed,
            mode=rfq.mode,
            deadline_iso=rfq.deadline_iso,
            inventory_snapshot=rfq.inventory_snapshot,
        )
    )
    offers: list[Offer] = []
    for sku in resp.skus:
        offers.append(
            Offer(
                order_id=rfq.order_id,
                center_id=rfq.center_id,
                sku=sku.get("sku", ""),
                blood_type=sku.get("blood_type", rfq.blood_type),
                sla_tier=sku.get("sla_tier", SLATier.NORMAL.value),
                price_per_unit=float(sku.get("price_per_unit", 0.0)),
                eta_minutes=int(sku.get("eta_minutes", 0)),
                units_available=int(sku.get("units_available", 0)),
                tested=bool(sku.get("tested", True)),
                merchant_id=resp.merchant_id,
                valid_until_iso=rfq.deadline_iso,
            )
        )
    return offers


def build_rfq(
    repos: LifeLinkRepositories,
    request: BloodRequest,
    center_id: str,
    order_id: str,
) -> RequestForQuote:
    """Build a ``RequestForQuote`` for one center, with a fresh inventory snapshot."""
    return RequestForQuote(
        order_id=order_id,
        center_id=center_id,
        blood_type=request.blood_type.value,
        units_needed=request.units_needed,
        mode=request.mode.value,
        deadline_iso=request.deadline.isoformat(),
        inventory_snapshot=_inventory_snapshot(repos, center_id),
    )


def _eligible_donor_centers(
    repos: LifeLinkRepositories, request: BloodRequest, now: datetime
) -> set[str]:
    """Center ids that have at least one eligible donor for this request.

    Mirrors ``lifelink.orchestrator.center_offers._has_eligible_donor`` so the
    networked negotiation's fresh-offer feasibility matches the in-process
    allocation's ``has_eligible_donor`` flag exactly.
    """
    from lifelink.orchestrator.center_offers import _has_eligible_donor

    eligible: set[str] = set()
    for center in repos.centers.list():
        has_donor, _ = _has_eligible_donor(repos, center, request, now)
        if has_donor:
            eligible.add(center.id)
    return eligible


def _filter_offers_by_donor_eligibility(
    offers: list[Offer], eligible_centers: set[str]
) -> list[Offer]:
    """Drop fresh (untested) offers from centers without an eligible donor.

    Tested-stock offers are always kept. This keeps the negotiation's fresh-offer
    feasibility aligned with ``allocate_normal`` (which only treats a center as
    fresh-eligible when it has an eligible donor).
    """
    return [o for o in offers if o.tested or o.center_id in eligible_centers]


# --------------------------------------------------------------------------- #
# Center-side negotiation Protocol (Almanac-registered via publish_manifest)
# --------------------------------------------------------------------------- #


def build_center_negotiation_protocol(center: CenterAgent) -> Protocol:
    """Build the uAgents negotiation Protocol for one Center agent.

    Handlers:
    - ``RequestForQuote`` → builds Offers from config + snapshot, sends one
      ``Offer`` per SKU back to the sender.
    - ``AcceptOffer`` → records the acceptance and replies with ``OfferAck``.
    - ``RejectOffer`` → replies with ``OfferAck`` (rejected).

    The protocol is registered with ``publish_manifest=True`` when included on a
    hosted agent so the negotiation schemas are Almanac-discoverable.
    """
    _check_uagents()
    from .uagents_models import (
        AcceptOfferModel,
        RejectOfferModel,
        RequestForQuoteModel,
        accept_offer_from_model,
        offer_ack_to_model,
        offer_to_model,
        reject_offer_from_model,
        request_for_quote_from_model,
    )

    proto = Protocol(name=NEGOTIATION_PROTOCOL_NAME, version="0.1.0")

    @proto.on_message(RequestForQuoteModel)
    async def _on_rfq(ctx: Context, sender: str, msg: RequestForQuoteModel) -> None:
        rfq = request_for_quote_from_model(msg)
        ctx.logger.info(
            f"Center {center.center_id} received RFQ: {rfq.units_needed}u "
            f"{rfq.blood_type} mode={rfq.mode}"
        )
        offers = build_offers_for_rfq(center, rfq)
        if not offers:
            # No SKUs available — still reply with an empty marker so the
            # negotiator can finalize this center's round-trip.
            offers = [
                Offer(
                    order_id=rfq.order_id,
                    center_id=center.center_id,
                    blood_type=rfq.blood_type,
                    sla_tier=SLATier.NORMAL.value,
                )
            ]
        for offer in offers:
            await ctx.send(sender, offer_to_model(offer))

    @proto.on_message(AcceptOfferModel)
    async def _on_accept(ctx: Context, sender: str, msg: AcceptOfferModel) -> None:
        accept = accept_offer_from_model(msg)
        ctx.logger.info(
            f"Center {center.center_id} ACCEPTED offer sku={accept.sku} "
            f"units={accept.units} @ ${accept.price_per_unit}/u"
        )
        await ctx.send(
            sender,
            offer_ack_to_model(
                OfferAck(
                    order_id=accept.order_id,
                    center_id=center.center_id,
                    sku=accept.sku,
                    status="accepted",
                    receipt_id=f"negotiate-accept-{accept.order_id}-{center.center_id}",
                )
            ),
        )

    @proto.on_message(RejectOfferModel)
    async def _on_reject(ctx: Context, sender: str, msg: RejectOfferModel) -> None:
        reject = reject_offer_from_model(msg)
        ctx.logger.info(f"Center {center.center_id} REJECTED: {reject.reason}")
        await ctx.send(
            sender,
            offer_ack_to_model(
                OfferAck(
                    order_id=reject.order_id,
                    center_id=center.center_id,
                    status="rejected",
                )
            ),
        )

    return proto


def create_negotiation_center_agent(
    center_id: str, repos: LifeLinkRepositories, port: int = 0
) -> Agent:
    """Create a Center uAgent wired only with the negotiation protocol.

    Used by the one-shot bus runner. The seed is derived from the global
    ``agent_seed`` helper so addresses are deterministic per operator.
    """
    _check_uagents()
    center = CenterAgent(center_id, repos)
    agent = Agent(
        name=f"negotiation-center-{center_id}",
        seed=agent_seed(f"negotiation-center-{center_id}"),
        port=port,
    )
    proto = build_center_negotiation_protocol(center)
    agent.include(proto, publish_manifest=True)
    return agent


# --------------------------------------------------------------------------- #
# Negotiation outcome (shared by networked + fallback paths)
# --------------------------------------------------------------------------- #


@dataclass
class NegotiationOutcome:
    """Result of a negotiation phase, with narration lines for ASI:One."""

    result: NegotiationResult
    narration: list[str] = field(default_factory=list)
    accepted_acks: list[OfferAck] = field(default_factory=list)
    rejected_acks: list[OfferAck] = field(default_factory=list)
    networked: bool = False
    fallback_reason: str | None = None


# --------------------------------------------------------------------------- #
# In-process fallback negotiation (no uAgents required)
# --------------------------------------------------------------------------- #


def run_negotiation_in_process(
    repos: LifeLinkRepositories,
    request: BloodRequest,
    now: datetime,
    center_ids: list[str],
    order_id: str = "",
    llm_config: object | None = None,
) -> NegotiationOutcome:
    """Run the negotiation in-process as the documented local fallback.

    Calls each Center agent's offer logic directly (no bus), runs the same
    :func:`select_offers` rule, and produces the same narration contract as the
    networked path. Accept/Reject are recorded as in-memory ``OfferAck`` objects
    (no messages are sent).

    Issue 020 — when ``LIFELINK_LLM_NEGOTIATION`` is enabled and an
    ``llm_config`` is supplied, the LLM negotiation strategy runs on top of the
    rule-based selection (with a rule-based fallback on any LLM failure); the
    LLM rationale is appended to the narration. With the flag off (the default)
    behavior is unchanged — Issue 011 tests pass identically.
    """
    from lifelink.orchestrator.llm_negotiation import (
        LlmNegotiationConfig,
        select_with_strategy,
    )

    narration: list[str] = []
    offers: list[Offer] = []
    for center_id in center_ids:
        rfq = build_rfq(repos, request, center_id, order_id)
        narration.append(
            f"-> RFQ to {center_id}: {rfq.units_needed}u {rfq.blood_type} mode={rfq.mode}"
        )
        center = CenterAgent(center_id, repos)
        center_offers = build_offers_for_rfq(center, rfq)
        for o in center_offers:
            narration.append(
                f"<- Offer {center_id}: ${o.price_per_unit}/u "
                f"ETA {o.eta_minutes}min sla={o.sla_tier} "
                f"units={o.units_available} tested={o.tested}"
            )
        offers.extend(center_offers)

    eligible_centers = _eligible_donor_centers(repos, request, now)
    offers = _filter_offers_by_donor_eligibility(offers, eligible_centers)

    # Issue 020 — optional LLM strategy (rule-based fallback on any failure).
    cfg = llm_config if isinstance(llm_config, LlmNegotiationConfig) else None
    strategy_outcome = select_with_strategy(
        request,
        offers,
        now,
        order_id=order_id,
        llm_config=cfg,
    )
    result = strategy_outcome.result
    if strategy_outcome.narration:
        narration.extend(strategy_outcome.narration)

    accepted_acks: list[OfferAck] = []
    rejected_acks: list[OfferAck] = []

    if result.chosen is not None:
        chosen = result.chosen
        narration.append(
            f"== Selected {chosen.center_id}: ${chosen.price_per_unit}/u "
            f"ETA {chosen.eta_minutes}min sla={chosen.sla_tier}"
        )
        narration.append(f"✓ Accepted {chosen.center_id}")
        accepted_acks.append(
            OfferAck(
                order_id=order_id,
                center_id=chosen.center_id,
                sku=chosen.sku,
                status="accepted",
                receipt_id=f"negotiate-accept-{order_id}-{chosen.center_id}",
            )
        )
    else:
        narration.append("== No feasible center offers (all rejected).")

    for cid in result.rejected_center_ids:
        narration.append(f"✗ Rejected {cid}")
        rejected_acks.append(
            OfferAck(
                order_id=order_id,
                center_id=cid,
                status="rejected",
            )
        )

    return NegotiationOutcome(
        result=result,
        narration=narration,
        accepted_acks=accepted_acks,
        rejected_acks=rejected_acks,
        networked=False,
        fallback_reason="in-process fallback (no uAgents bus)",
    )


# --------------------------------------------------------------------------- #
# Networked negotiation over a one-shot Bureau (real uAgent-to-uAgent messaging)
# --------------------------------------------------------------------------- #


def _free_port() -> int:
    """Pick an ephemeral free TCP port for the one-shot Bureau."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def run_negotiation_over_bus(
    repos: LifeLinkRepositories,
    request: BloodRequest,
    now: datetime,
    center_ids: list[str],
    order_id: str = "",
    timeout: float = 15.0,
    offer_grace: float = 1.5,
) -> NegotiationOutcome:
    """Run the full RFQ → Offer → Accept/Reject negotiation over a local Bureau.

    Spins a one-shot ``Bureau`` containing one Center uAgent per ``center_id``
    (each wired with the negotiation protocol) plus a negotiator uAgent. The
    negotiator broadcasts ``RequestForQuote`` messages via ``ctx.send``, collects
    ``Offer`` replies, waits a short grace for stragglers, runs the deterministic
    ``select_offers`` rule, then sends ``AcceptOffer``/``RejectOffer`` and
    collects ``OfferAck`` replies. The outcome (with narration lines) is returned
    to the caller.

    The Bureau runs in a daemon thread on an ephemeral port; the caller polls a
    thread-safe store until the outcome is ready or ``timeout`` elapses. On
    timeout/failure the caller is expected to fall back to
    :func:`run_negotiation_in_process`.
    """
    _check_uagents()
    from .uagents_models import (
        OfferAckModel,
        OfferModel,
        offer_ack_from_model,
        offer_from_model,
        request_for_quote_to_model,
    )

    if not center_ids:
        empty = NegotiationResult(
            order_id=order_id,
            mode=request.mode.value,
            reason="no candidate centers",
        )
        return NegotiationOutcome(
            result=empty, networked=True, fallback_reason="no candidate centers"
        )

    # Build center agents and capture their addresses (derived from seeds).
    center_agents = {cid: create_negotiation_center_agent(cid, repos) for cid in center_ids}
    center_addresses = {cid: a.address for cid, a in center_agents.items()}

    # Pre-build the RFQs (inventory snapshots read from the shared repos).
    rfqs = {cid: build_rfq(repos, request, cid, order_id) for cid in center_ids}

    store: dict = {"outcome": None}
    store_lock = threading.Lock()
    # In-memory negotiator state (NOT ctx.storage, which persists to JSON and
    # cannot serialize the Offer/OfferAck dataclasses).
    state: dict = {"offers": [], "acks": [], "finalized": False, "start": None}

    negotiator = Agent(
        name="lifelink-negotiator",
        seed=agent_seed("lifelink-negotiator"),
        port=0,
    )

    @negotiator.on_event("startup")
    async def _startup(ctx: Context) -> None:
        state["start"] = time.monotonic()
        # Broadcast RFQs.
        for cid, addr in center_addresses.items():
            rfq = rfqs[cid]
            ctx.logger.info(f"-> RFQ to {cid} ({addr}): {rfq.units_needed}u {rfq.blood_type}")
            await ctx.send(addr, request_for_quote_to_model(rfq))

    @negotiator.on_message(OfferModel)
    async def _on_offer(ctx: Context, sender: str, msg: OfferModel) -> None:
        offer = offer_from_model(msg)
        state["offers"].append(offer)
        ctx.logger.info(
            f"<- Offer {offer.center_id}: ${offer.price_per_unit}/u "
            f"ETA {offer.eta_minutes}min sla={offer.sla_tier}"
        )

    @negotiator.on_message(OfferAckModel)
    async def _on_ack(ctx: Context, sender: str, msg: OfferAckModel) -> None:
        ack = offer_ack_from_model(msg)
        state["acks"].append(ack)
        ctx.logger.info(f"<- Ack {ack.center_id}: {ack.status}")

    @negotiator.on_interval(period=0.2)
    async def _finalize(ctx: Context) -> None:
        if state["finalized"]:
            return
        start = state["start"] or time.monotonic()
        offers: list = state["offers"]
        responded = {o.center_id for o in offers}
        all_responded = responded >= set(center_addresses)
        elapsed = time.monotonic() - start
        grace_ok = elapsed > offer_grace
        # Finalize when every center answered, or after the grace window once we
        # have at least one offer, or near the overall timeout.
        if (all_responded and offers) or (offers and grace_ok) or elapsed > timeout - 1.0:
            state["finalized"] = True
            eligible_centers = _eligible_donor_centers(repos, request, now)
            feasible_offers = _filter_offers_by_donor_eligibility(offers, eligible_centers)
            result = select_offers(request, feasible_offers, now, order_id=order_id)
            narration: list[str] = []
            for cid in center_ids:
                rfq = rfqs[cid]
                narration.append(
                    f"-> RFQ to {cid}: {rfq.units_needed}u {rfq.blood_type} mode={rfq.mode}"
                )
            for o in offers:
                narration.append(
                    f"<- Offer {o.center_id}: ${o.price_per_unit}/u "
                    f"ETA {o.eta_minutes}min sla={o.sla_tier} "
                    f"units={o.units_available} tested={o.tested}"
                )
            accepted_acks: list[OfferAck] = []
            rejected_acks: list[OfferAck] = []
            if result.chosen is not None:
                chosen = result.chosen
                narration.append(
                    f"== Selected {chosen.center_id}: "
                    f"${chosen.price_per_unit}/u ETA {chosen.eta_minutes}min "
                    f"sla={chosen.sla_tier}"
                )
                narration.append(f"✓ Accepted {chosen.center_id}")
                accept = AcceptOffer(
                    order_id=order_id,
                    center_id=chosen.center_id,
                    sku=chosen.sku,
                    units=min(chosen.units_available, request.units_needed),
                    price_per_unit=chosen.price_per_unit,
                    eta_minutes=chosen.eta_minutes,
                )
                from .uagents_models import accept_offer_to_model

                await ctx.send(center_addresses[chosen.center_id], accept_offer_to_model(accept))
            else:
                narration.append("== No feasible center offers (all rejected).")
            for cid in result.rejected_center_ids:
                narration.append(f"✗ Rejected {cid}")
                from .uagents_models import reject_offer_to_model

                await ctx.send(
                    center_addresses[cid],
                    reject_offer_to_model(
                        RejectOffer(
                            order_id=order_id,
                            center_id=cid,
                            reason="not selected by rule-based negotiation",
                        )
                    ),
                )
            # Wait briefly for acks, then publish the outcome.
            await asyncio_sleep(0.5)
            for ack in state["acks"]:
                if ack.status == "accepted":
                    accepted_acks.append(ack)
                else:
                    rejected_acks.append(ack)
            outcome = NegotiationOutcome(
                result=result,
                narration=narration,
                accepted_acks=accepted_acks,
                rejected_acks=rejected_acks,
                networked=True,
            )
            with store_lock:
                store["outcome"] = outcome
            ctx.logger.info("Negotiation finalized.")

    # Run the Bureau in a daemon thread on an ephemeral port. Each call gets a
    # fresh asyncio event loop so back-to-back negotiations (e.g. in the test
    # suite) don't reuse a closed loop from a prior Bureau in the same process.
    import asyncio

    port = _free_port()
    fresh_loop = asyncio.new_event_loop()
    bureau = Bureau(
        agents=list(center_agents.values()) + [negotiator],
        port=port,
        loop=fresh_loop,
    )
    thread = threading.Thread(target=bureau.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with store_lock:
            if store["outcome"] is not None:
                return store["outcome"]
        time.sleep(0.05)
    # Timed out — signal the caller to fall back.
    return NegotiationOutcome(
        result=NegotiationResult(
            order_id=order_id,
            mode=request.mode.value,
            reason="networked negotiation timed out",
        ),
        narration=[
            f"!! Networked negotiation timed out after {timeout}s — "
            f"falling back to local execution."
        ],
        networked=False,
        fallback_reason=f"networked negotiation timed out after {timeout}s",
    )


async def asyncio_sleep(seconds: float) -> None:
    """Thin wrapper around ``asyncio.sleep`` (kept import-light at module top)."""
    import asyncio

    await asyncio.sleep(seconds)
