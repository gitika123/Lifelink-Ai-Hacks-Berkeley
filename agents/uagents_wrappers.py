"""uAgents wrappers — create real uAgents from the agent classes (Issue 005/007).

This module creates uAgents ``Agent`` instances for each LifeLink agent and
registers real message handlers for the schemas in
``lifelink.agent_messages`` (via the ``uagents.Model`` adapters in
``agents.uagents_models``). In uAgents mode the agents actually exchange
messages over the uAgents network; in direct mode the Orchestrator calls the
same agent methods in-process (see ``scripts/run_agent_demo.py --direct``).

The Hospital Agent additionally includes the official uAgents Chat Protocol
(see ``agents.chat_protocol``) so it can receive natural-language messages
from ASI:One and reply with concise status text.

Agentverse hosting (Issue 007) is gated by env vars via
``agents.config.agentverse_agent_kwargs`` — no secrets are hardcoded. The
Orchestrator is always local (state authority).

If ``uagents`` is not installed, the module raises ``ImportError`` with a clear
message. The direct-mode demo script (``run_agent_demo.py --direct``) does NOT
import this module, so the demo works without uAgents installed.
"""

from __future__ import annotations

try:
    from uagents import Agent, Context
    HAS_UAGENTS = True
except ImportError:
    HAS_UAGENTS = False
    Agent = None  # type: ignore[assignment,misc]
    Context = None  # type: ignore[assignment,misc]

from lifelink.adapters.fet_ledger import get_fet_ledger
from lifelink.adapters.payment_gateway import get_payment_gateway
from lifelink.persistence.repositories import LifeLinkRepositories

from .center_agent import CenterAgent
from .config import (
    CENTER_CONFIGS,
    COURIER_AGENT_NAME,
    COURIER_AGENT_PORT,
    CUSTODY_AGENT_NAME,
    CUSTODY_AGENT_PORT,
    DISCOVERY_AGENT_NAME,
    DISCOVERY_AGENT_PORT,
    DONOR_CONFIGS,
    DONOR_PERSONAL_AGENT_NAME,
    DONOR_PERSONAL_AGENT_PORT,
    HOSPITAL_AGENT_NAME,
    HOSPITAL_AGENT_PORT,
    HOSPITAL_CONFIGS,
    ORCHESTRATOR_AGENT_NAME,
    ORCHESTRATOR_AGENT_PORT,
    PAYMENT_AGENT_NAME,
    PAYMENT_AGENT_PORT,
    agent_seed,
    agentverse_agent_kwargs,
    agentverse_mailbox_enabled,
)
from .courier_agent import CourierAgent
from .custody_agent import CustodyAgent
from .discovery_agent import DiscoveryAgent
from .donor_agent import DonorAgentWrapper
from .hospital_agent import HospitalAgent
from .intake_protocol import build_center_intake_protocol
from .orchestrator_agent import OrchestratorAgent
from .payment_agent import PaymentAgent
from .premade_enrichment import premade_enrichment_config_from_env


def _check_uagents() -> None:
    if not HAS_UAGENTS:
        raise ImportError(
            "uagents is not installed. Install it with: pip install uagents\n"
            "Or run the demo in direct mode: python scripts/run_agent_demo.py --direct"
        )


# --------------------------------------------------------------------------- #
# Hospital Agent — ASI:One front door (Chat Protocol) + RequestForward handler
# --------------------------------------------------------------------------- #


def create_hospital_agent(
    repos: LifeLinkRepositories, hospital_id: str, port: int | None = None, db=None
) -> Agent:
    """Create the Hospital Personal Agent as a uAgent.

    Includes the official uAgents Chat Protocol so ASI:One can message it with
    natural-language blood requests, plus a ``RequestForwardModel`` handler for
    structured forwards from other agents.

    A live payment gateway is injected via ``get_payment_gateway()`` so the
    chat front door runs the real authorize/capture path (Stripe when
    ``STRIPE_SECRET_KEY`` is set, else the dry-run gateway). ``load_env()``
    must have already run for the env-var-gated gateway to pick up credentials.

    Args:
        repos: LifeLink repositories
        hospital_id: Hospital ID (e.g., "hosp-1", "hosp-2")
        port: Port for the agent (defaults to HOSPITAL_AGENT_PORT for backward compatibility)
        db: Legacy database parameter (unused)
    """
    _check_uagents()
    from lifelink.agent_messages import AllocationResultMessage

    from .chat_protocol import build_chat_protocol
    from .uagents_models import (
        RequestForwardModel,
        allocation_result_to_model,
    )

    # Use provided port or default to HOSPITAL_AGENT_PORT for backward compatibility
    agent_port = port or HOSPITAL_AGENT_PORT
    agent_name = f"{HOSPITAL_AGENT_NAME}-{hospital_id}"

    # A mailbox agent connects OUT to Agentverse; passing a local ``endpoint``
    # makes uAgents advertise that endpoint instead and overrides the mailbox
    # ("Endpoint configuration overrides mailbox setting"). So only advertise a
    # local endpoint when NOT hosting via mailbox.
    av_kwargs = agentverse_agent_kwargs(f"hospital-{hospital_id}")
    hospital_kwargs: dict = {
        "name": agent_name,
        "port": agent_port,
        "seed": agent_seed(f"hospital-{hospital_id}"),
    }
    if not av_kwargs.get("mailbox"):
        hospital_kwargs["endpoint"] = f"http://127.0.0.1:{agent_port}"
    agent = Agent(**hospital_kwargs, **av_kwargs)
    # Live construction site: inject the real/dry-run gateway AFTER load_env()
    # has populated STRIPE_SECRET_KEY. The HospitalAgent default is None; only
    # this live entrypoint supplies a concrete gateway.
    gateway = get_payment_gateway()
    # Issue 012: also wire a Courier agent + FET ledger so the chat front door
    # runs the on-chain FET logistics payment at dispatch (real testnet transfer
    # when FET_MNEMONIC + cosmpy are configured, labeled simulated fallback
    # otherwise). The courier's receiving address comes from FET_COURIER_ADDRESS.
    import os as _os

    courier_address = _os.environ.get("FET_COURIER_ADDRESS", "").strip()
    # Issue 017: pass ``repos`` so the courier can look up pickup/delivery
    # coordinates and compute ETA via the Geo/Maps MCP client (real MCP server
    # over stdio when ``mcp`` is installed, seeded offline fallback otherwise).
    courier = CourierAgent("courier-1", fet_address=courier_address, repos=repos)
    fet_ledger = get_fet_ledger()
    # Issue 018: optional premade Agentverse weather-agent enrichment. Built
    # from env vars (enabled when LIFELINK_PREMADE_WEATHER_AGENT_ADDRESS is
    # set). When unset, ``None`` -> the enrichment is skipped and the chat
    # front door behaves exactly as before (offline-safe).
    premade_enrichment = premade_enrichment_config_from_env()
    hospital = HospitalAgent(
        hospital_id, repos, gateway=gateway, courier=courier, fet_ledger=fet_ledger,
        premade_enrichment=premade_enrichment,
    )
    mailbox_on = agentverse_mailbox_enabled()

    @agent.on_event("startup")
    async def _startup(ctx: Context) -> None:
        hosting_mode = "mailbox=enabled" if mailbox_on else "mailbox=local"
        ctx.logger.info(
            f"Hospital agent address={agent.address} | {hosting_mode} "
            f"| gateway={gateway.backend} | fet_ledger={fet_ledger.backend}"
        )
        # Issue 010: seed reference data once, idempotently, at startup — NOT on
        # every chat message. ``ensure_seeded`` is a no-op when the store already
        # has a hospital, so restarting the agent never wipes persisted orders.
        from lifelink.fixtures import ensure_seeded

        ensure_seeded(repos)
        ctx.logger.info(f"Hospital Agent started: {hospital_id}")
        ctx.storage.set("hospital_id", hospital_id)

    # Chat Protocol — ASI:One front door. Pass the seed's fixed, tz-aware
    # DEMO_NOW so the live flow uses the same reference time as the seeded
    # scenarios (deterministic deadlines/donor intervals; avoids naive/aware
    # datetime mismatches against seeded data).
    #
    # Issue 010: the per-request ``db.reset() + seed_dataset()`` hack is removed.
    # Seeding is now an explicit, idempotent bootstrap/ops action (the
    # ``ensure_seeded`` call above on startup, or ``scripts/seed_demo.py`` /
    # ``scripts/reset_demo.py`` for a clean rehearsal). Every chat request
    # creates a distinct persisted order keyed by an idempotency key derived
    # from the ChatMessage id, so retries do not double-charge.
    from lifelink.fixtures import DEMO_NOW

    chat_proto = build_chat_protocol(hospital, reference_time=DEMO_NOW)
    agent.include(chat_proto, publish_manifest=True)

    # Structured RequestForward handler (other agents -> Hospital).
    @agent.on_message(RequestForwardModel)
    async def _handle_request_forward(ctx: Context, sender: str, msg: RequestForwardModel) -> None:
        ctx.logger.info(
            f"Hospital received RequestForward from {sender}: order={msg.order_id}"
        )
        # Acknowledge by echoing an AllocationResult placeholder. The real
        # allocation is produced by the Orchestrator; the Hospital just records
        # the forward for visibility.
        hospital.receive_allocation_result(AllocationResultMessage(
            order_id=msg.order_id, order_status="FORWARDED",
        ))
        await ctx.send(sender, allocation_result_to_model(AllocationResultMessage(
            order_id=msg.order_id, order_status="FORWARDED",
            next_event="ORCHESTRATOR_RUN",
        )))

    return agent


# --------------------------------------------------------------------------- #
# Orchestrator Agent — always local, state authority
# --------------------------------------------------------------------------- #


def create_orchestrator_agent(repos: LifeLinkRepositories) -> Agent:
    """Create the Orchestrator Agent as a uAgent (always local)."""
    _check_uagents()

    from .uagents_models import (
        AuthorizePaymentModel,
        CancelPaymentModel,
        CheckoutRequestModel,
        DiscoverCentersModel,
        FinalizeCaptureModel,
        OfferRequestModel,
        RequestForwardModel,
        authorize_payment_from_model,
        cancel_payment_from_model,
        checkout_request_from_model,
        discover_response_to_model,
        finalize_capture_from_model,
        offer_request_from_model,
        offer_response_to_model,
    )

    agent = Agent(
        name=ORCHESTRATOR_AGENT_NAME,
        port=ORCHESTRATOR_AGENT_PORT,
        seed=agent_seed("orchestrator"),
        endpoint=f"http://127.0.0.1:{ORCHESTRATOR_AGENT_PORT}",
        # Orchestrator is ALWAYS local — never hosted on Agentverse.
    )
    orchestrator = OrchestratorAgent(repos)

    @agent.on_event("startup")
    async def _startup(ctx: Context) -> None:
        ctx.logger.info("Orchestrator Agent started (local, state authority)")

    @agent.on_message(RequestForwardModel)
    async def _handle_forward(ctx: Context, sender: str, msg: RequestForwardModel) -> None:
        ctx.logger.info(f"Orchestrator received forward order={msg.order_id} from {sender}")
        # The Orchestrator runs the full Normal flow inline (reuses flow.py).
        from datetime import datetime, timezone
        now = datetime.fromisoformat(msg.now_iso) if msg.now_iso else datetime.now(timezone.utc)
        raw = msg.raw_request
        orchestrator.run_normal_flow(
            raw, now, hospital_id=msg.hospital_id, order_id=msg.order_id or None,
        )

    @agent.on_message(DiscoverCentersModel)
    async def _handle_discover(ctx: Context, sender: str, msg: DiscoverCentersModel) -> None:
        from lifelink.agent_messages import DiscoverCentersMessage
        resp = orchestrator._discovery.handle_discover(DiscoverCentersMessage(
            order_id=msg.order_id, blood_type=msg.blood_type, mode=msg.mode,
        ))
        await ctx.send(sender, discover_response_to_model(resp))

    @agent.on_message(OfferRequestModel)
    async def _handle_offer_req(ctx: Context, sender: str, msg: OfferRequestModel) -> None:
        resp = orchestrator._get_center_agent(msg.center_id).handle_offer_request(
            offer_request_from_model(msg)
        )
        await ctx.send(sender, offer_response_to_model(resp))

    @agent.on_message(CheckoutRequestModel)
    async def _handle_checkout(ctx: Context, sender: str, msg: CheckoutRequestModel) -> None:
        from .uagents_models import checkout_receipt_to_model
        resp = orchestrator._get_center_agent(msg.center_id).handle_checkout(
            checkout_request_from_model(msg)
        )
        await ctx.send(sender, checkout_receipt_to_model(resp))

    @agent.on_message(AuthorizePaymentModel)
    async def _handle_authorize(ctx: Context, sender: str, msg: AuthorizePaymentModel) -> None:
        from .uagents_models import payment_result_to_model
        resp = orchestrator._payment.handle_authorize(authorize_payment_from_model(msg))
        await ctx.send(sender, payment_result_to_model(resp))

    @agent.on_message(FinalizeCaptureModel)
    async def _handle_finalize(ctx: Context, sender: str, msg: FinalizeCaptureModel) -> None:
        from .uagents_models import payment_result_to_model
        resp = orchestrator._payment.handle_finalize_capture(finalize_capture_from_model(msg))
        await ctx.send(sender, payment_result_to_model(resp))

    @agent.on_message(CancelPaymentModel)
    async def _handle_cancel(ctx: Context, sender: str, msg: CancelPaymentModel) -> None:
        from .uagents_models import payment_result_to_model
        resp = orchestrator._payment.handle_cancel(cancel_payment_from_model(msg))
        await ctx.send(sender, payment_result_to_model(resp))

    return agent


# --------------------------------------------------------------------------- #
# Discovery Agent
# --------------------------------------------------------------------------- #


def create_discovery_agent(repos: LifeLinkRepositories) -> Agent:
    """Create the Discovery Agent as a uAgent."""
    _check_uagents()
    from .uagents_models import (
        DiscoverCentersModel,
        discover_centers_from_model,
        discover_response_to_model,
    )

    agent = Agent(
        name=DISCOVERY_AGENT_NAME,
        port=DISCOVERY_AGENT_PORT,
        seed=agent_seed("discovery"),
        endpoint=f"http://127.0.0.1:{DISCOVERY_AGENT_PORT}",
        **agentverse_agent_kwargs("discovery"),
    )
    discovery = DiscoveryAgent(repos)

    @agent.on_event("startup")
    async def _startup(ctx: Context) -> None:
        ctx.logger.info("Discovery Agent started")

    @agent.on_message(DiscoverCentersModel)
    async def _handle_discover(ctx: Context, sender: str, msg: DiscoverCentersModel) -> None:
        ctx.logger.info(f"Discovery request: blood_type={msg.blood_type} mode={msg.mode}")
        resp = discovery.handle_discover(discover_centers_from_model(msg))
        await ctx.send(sender, discover_response_to_model(resp))

    return agent


# --------------------------------------------------------------------------- #
# Payment Agent
# --------------------------------------------------------------------------- #


def create_payment_agent(repos: LifeLinkRepositories) -> Agent:
    """Create the Payment Agent as a uAgent."""
    _check_uagents()
    from .uagents_models import (
        AuthorizePaymentModel,
        CancelPaymentModel,
        FinalizeCaptureModel,
        authorize_payment_from_model,
        cancel_payment_from_model,
        finalize_capture_from_model,
        payment_result_to_model,
    )

    agent = Agent(
        name=PAYMENT_AGENT_NAME,
        port=PAYMENT_AGENT_PORT,
        seed=agent_seed("payment"),
        endpoint=f"http://127.0.0.1:{PAYMENT_AGENT_PORT}",
        **agentverse_agent_kwargs("payment"),
    )
    payment = PaymentAgent(repos)

    @agent.on_event("startup")
    async def _startup(ctx: Context) -> None:
        ctx.logger.info("Payment Agent started")

    @agent.on_message(AuthorizePaymentModel)
    async def _handle_authorize(ctx: Context, sender: str, msg: AuthorizePaymentModel) -> None:
        ctx.logger.info(f"Payment authorize: allocation={msg.allocation_id}")
        resp = payment.handle_authorize(authorize_payment_from_model(msg))
        await ctx.send(sender, payment_result_to_model(resp))

    @agent.on_message(FinalizeCaptureModel)
    async def _handle_finalize(ctx: Context, sender: str, msg: FinalizeCaptureModel) -> None:
        ctx.logger.info(f"Payment finalize: allocation={msg.allocation_id}")
        resp = payment.handle_finalize_capture(finalize_capture_from_model(msg))
        await ctx.send(sender, payment_result_to_model(resp))

    @agent.on_message(CancelPaymentModel)
    async def _handle_cancel(ctx: Context, sender: str, msg: CancelPaymentModel) -> None:
        ctx.logger.info(f"Payment cancel: allocation={msg.allocation_id}")
        resp = payment.handle_cancel(cancel_payment_from_model(msg))
        await ctx.send(sender, payment_result_to_model(resp))

    return agent


# --------------------------------------------------------------------------- #
# Custody Agent
# --------------------------------------------------------------------------- #


def create_custody_agent(repos: LifeLinkRepositories) -> Agent:
    """Create the Custody Agent as a uAgent."""
    _check_uagents()
    from .uagents_models import (
        DispatchUnitModel,
        ReceiveUnitModel,
        VerifyChainModel,
        custody_receipt_to_model,
        dispatch_unit_from_model,
        receive_unit_from_model,
        verify_chain_from_model,
        verify_chain_result_to_model,
    )

    agent = Agent(
        name=CUSTODY_AGENT_NAME,
        port=CUSTODY_AGENT_PORT,
        seed=agent_seed("custody"),
        endpoint=f"http://127.0.0.1:{CUSTODY_AGENT_PORT}",
        **agentverse_agent_kwargs("custody"),
    )
    custody = CustodyAgent(repos)

    @agent.on_event("startup")
    async def _startup(ctx: Context) -> None:
        ctx.logger.info("Custody Agent started")

    @agent.on_message(DispatchUnitModel)
    async def _handle_dispatch(ctx: Context, sender: str, msg: DispatchUnitModel) -> None:
        ctx.logger.info(f"Custody dispatch: unit={msg.unit_id} from={msg.signer_id}")
        resp = custody.handle_dispatch(dispatch_unit_from_model(msg))
        await ctx.send(sender, custody_receipt_to_model(resp))

    @agent.on_message(ReceiveUnitModel)
    async def _handle_receive(ctx: Context, sender: str, msg: ReceiveUnitModel) -> None:
        ctx.logger.info(f"Custody receive: unit={msg.unit_id} at={msg.signer_id}")
        resp = custody.handle_receive(receive_unit_from_model(msg))
        await ctx.send(sender, custody_receipt_to_model(resp))

    @agent.on_message(VerifyChainModel)
    async def _handle_verify(ctx: Context, sender: str, msg: VerifyChainModel) -> None:
        ctx.logger.info(f"Custody verify: unit={msg.unit_id}")
        resp = custody.handle_verify_chain(verify_chain_from_model(msg))
        await ctx.send(sender, verify_chain_result_to_model(resp))

    return agent


# --------------------------------------------------------------------------- #
# Courier Agent (cold-chain logistics) — Issue 012
# --------------------------------------------------------------------------- #


def create_courier_agent(repos: LifeLinkRepositories) -> Agent:
    """Create the Courier Agent as a uAgent.

    Exposes the transport-quote + transport-confirm protocol so the Hospital/
    Orchestrator can request a cold-chain transport quote and confirm it. The
    courier's on-chain receiving address is read from ``FET_COURIER_ADDRESS``
    (empty by default -> simulated fallback for the FET payment).
    """
    _check_uagents()
    import os as _os

    from .uagents_models import (
        TransportConfirmModel,
        TransportQuoteRequestModel,
        transport_confirm_from_model,
        transport_confirmed_to_model,
        transport_quote_request_from_model,
        transport_quote_response_to_model,
    )

    av_kwargs = agentverse_agent_kwargs("courier")
    courier_kwargs: dict = {
        "name": COURIER_AGENT_NAME,
        "port": COURIER_AGENT_PORT,
        "seed": agent_seed("courier"),
    }
    if not av_kwargs.get("mailbox"):
        courier_kwargs["endpoint"] = f"http://127.0.0.1:{COURIER_AGENT_PORT}"
    agent = Agent(**courier_kwargs, **av_kwargs)
    courier_address = _os.environ.get("FET_COURIER_ADDRESS", "").strip()
    # Issue 017: pass ``repos`` so the courier computes ETA via the Geo/Maps
    # MCP client when pickup/delivery coordinates are available.
    courier = CourierAgent("courier-1", fet_address=courier_address, repos=repos)

    @agent.on_event("startup")
    async def _startup(ctx: Context) -> None:
        ctx.logger.info(
            f"Courier Agent started: courier-1 "
            f"(fet_address={'set' if courier_address else 'simulated'})"
        )

    @agent.on_message(TransportQuoteRequestModel)
    async def _handle_quote(ctx: Context, sender: str, msg: TransportQuoteRequestModel) -> None:
        ctx.logger.info(f"Courier quote request: {msg.units}u order={msg.order_id}")
        resp = courier.handle_quote_request(transport_quote_request_from_model(msg))
        await ctx.send(sender, transport_quote_response_to_model(resp))

    @agent.on_message(TransportConfirmModel)
    async def _handle_confirm(ctx: Context, sender: str, msg: TransportConfirmModel) -> None:
        ctx.logger.info(f"Courier confirm: quote={msg.quote_id} order={msg.order_id}")
        resp = courier.handle_confirm(transport_confirm_from_model(msg))
        await ctx.send(sender, transport_confirmed_to_model(resp))

    return agent


# --------------------------------------------------------------------------- #
# Center Agent — one class, 3 instances from config
# --------------------------------------------------------------------------- #


def create_center_agent(center_id: str, port: int, repos: LifeLinkRepositories) -> Agent:
    """Create one Center Agent as a uAgent."""
    _check_uagents()
    from .negotiation_protocol import build_center_negotiation_protocol
    from .uagents_models import (
        CheckoutRequestModel,
        OfferRequestModel,
        checkout_receipt_to_model,
        checkout_request_from_model,
        offer_request_from_model,
        offer_response_to_model,
    )

    av_kwargs = agentverse_agent_kwargs(center_id)
    center_kwargs: dict = {
        "name": f"center-{center_id}",
        "port": port,
        "seed": agent_seed(f"center-{center_id}"),
    }
    if not av_kwargs.get("mailbox"):
        center_kwargs["endpoint"] = f"http://127.0.0.1:{port}"
    agent = Agent(**center_kwargs, **av_kwargs)
    center = CenterAgent(center_id, repos)

    @agent.on_event("startup")
    async def _startup(ctx: Context) -> None:
        ctx.logger.info(f"Center Agent started: {center_id}")

    @agent.on_message(OfferRequestModel)
    async def _handle_offer(ctx: Context, sender: str, msg: OfferRequestModel) -> None:
        ctx.logger.info(f"Center {center_id} offer request: {msg.units_needed}u {msg.blood_type}")
        resp = center.handle_offer_request(offer_request_from_model(msg))
        await ctx.send(sender, offer_response_to_model(resp))

    @agent.on_message(CheckoutRequestModel)
    async def _handle_checkout(ctx: Context, sender: str, msg: CheckoutRequestModel) -> None:
        ctx.logger.info(f"Center {center_id} checkout: allocation={msg.allocation_id}")
        resp = center.handle_checkout(checkout_request_from_model(msg))
        await ctx.send(sender, checkout_receipt_to_model(resp))

    # Issue 011: include the networked negotiation protocol (RFQ -> Offer ->
    # Accept/Reject) so the Center participates in genuine uAgent-to-uAgent
    # messaging. publish_manifest=True registers it with the Almanac when hosted.
    agent.include(build_center_negotiation_protocol(center), publish_manifest=True)

    # Issue 015: include the donor intake protocol so the Center can handle
    # donor intake submissions from the Donor Personal Agent.
    agent.include(build_center_intake_protocol(center), publish_manifest=True)

    return agent


# --------------------------------------------------------------------------- #
# Donor Personal Agent — one class, 3 instances from config
# --------------------------------------------------------------------------- #


def create_donor_agent(
    donor_id: str, center_id: str, port: int, repos: LifeLinkRepositories
) -> Agent:
    """Create one Donor Personal Agent as a uAgent."""
    _check_uagents()
    from .uagents_models import (
        DonorRequestModel,
        donor_request_from_model,
        donor_response_to_model,
    )

    # A mailbox agent connects OUT to Agentverse; a local ``endpoint`` overrides
    # the mailbox setting, so only advertise it when NOT hosting via mailbox.
    av_kwargs = agentverse_agent_kwargs(f"donor-{donor_id}")
    donor_kwargs: dict = {
        "name": f"donor-{donor_id}",
        "port": port,
        "seed": agent_seed(f"donor-{donor_id}"),
    }
    if not av_kwargs.get("mailbox"):
        donor_kwargs["endpoint"] = f"http://127.0.0.1:{port}"
    agent = Agent(**donor_kwargs, **av_kwargs)
    donor = DonorAgentWrapper(donor_id, center_id, repos)

    @agent.on_event("startup")
    async def _startup(ctx: Context) -> None:
        ctx.logger.info(f"Donor Agent started: {donor_id} @ {center_id}")

    @agent.on_message(DonorRequestModel)
    async def _handle_donor_req(ctx: Context, sender: str, msg: DonorRequestModel) -> None:
        ctx.logger.info(f"Donor {donor_id} request: {msg.units_needed}u {msg.blood_type}")
        resp = donor.handle_donor_request(donor_request_from_model(msg))
        await ctx.send(sender, donor_response_to_model(resp))

    return agent


# --------------------------------------------------------------------------- #
# Donor Personal Agent for self-service onboarding (Issue 015)
# --------------------------------------------------------------------------- #


def create_donor_personal_agent(
    repos: LifeLinkRepositories,
    origin_coords: tuple[float, float] | None = None,
) -> Agent:
    """Create the Donor Personal Agent as a uAgent.

    Includes the official uAgents Chat Protocol so ASI:One can message it with
    natural-language donation requests. The agent guides donors through center
    discovery, triage, and intake Q&A, culminating in registration at the chosen
    center.
    """
    _check_uagents()
    from lifelink.fixtures import DEMO_NOW

    from .donor_chat_protocol import build_donor_chat_protocol
    from .donor_onboarding_agent import DonorOnboardingAgent

    av_kwargs = agentverse_agent_kwargs("donor-personal")
    donor_kwargs: dict = {
        "name": DONOR_PERSONAL_AGENT_NAME,
        "port": DONOR_PERSONAL_AGENT_PORT,
        "seed": agent_seed("donor-personal"),
    }
    if not av_kwargs.get("mailbox"):
        donor_kwargs["endpoint"] = f"http://127.0.0.1:{DONOR_PERSONAL_AGENT_PORT}"
    agent = Agent(**donor_kwargs, **av_kwargs)

    donor_agent = DonorOnboardingAgent(repos, origin_coords=origin_coords)

    @agent.on_event("startup")
    async def _startup(ctx: Context) -> None:
        hosting_mode = "mailbox=enabled" if agentverse_mailbox_enabled() else "mailbox=local"
        ctx.logger.info(
            f"Donor Personal Agent address={agent.address} | {hosting_mode}"
        )
        # Seed reference data idempotently at startup.
        from lifelink.fixtures import ensure_seeded

        ensure_seeded(repos)
        ctx.logger.info("Donor Personal Agent started")

    # Chat Protocol — ASI:One front door for donor onboarding.
    chat_proto = build_donor_chat_protocol(donor_agent, reference_time=DEMO_NOW)
    agent.include(chat_proto, publish_manifest=True)

    return agent


# --------------------------------------------------------------------------- #
# All agents
# --------------------------------------------------------------------------- #


def create_all_agents(repos: LifeLinkRepositories, hospital_id: str | None = None) -> list:
    """Create all LifeLink agents for local uAgents mode.

    Returns a list of uAgents ``Agent`` instances with real message handlers
    registered. Each should be started in its own process via ``agent.run()``
    or together via a ``Bureau`` (see ``scripts/run_agent_demo.py --start-all``).

    Now includes the Donor Personal Agent (Issue 015) and multiple hospital agents
    (Issue 019).

    Args:
        repos: LifeLink repositories
        hospital_id: Optional single hospital ID for backward compatibility.
                    If None, creates agents for all hospitals in HOSPITAL_CONFIGS.
    """
    _check_uagents()
    agents = [
        create_orchestrator_agent(repos),
        create_discovery_agent(repos),
        create_payment_agent(repos),
        create_custody_agent(repos),
        create_courier_agent(repos),
        create_donor_personal_agent(repos),
    ]

    # Create hospital agents: one per HOSPITAL_CONFIG, or single hospital if specified
    if hospital_id:
        # Backward compatibility: create single hospital agent
        agents.append(create_hospital_agent(repos, hospital_id))
    else:
        # Issue 019: create one hospital agent per config
        for cfg in HOSPITAL_CONFIGS:
            agents.append(create_hospital_agent(repos, cfg["hospital_id"], cfg["port"]))

    for cfg in CENTER_CONFIGS:
        agents.append(create_center_agent(cfg["center_id"], cfg["port"], repos))
    for cfg in DONOR_CONFIGS:
        agents.append(
            create_donor_agent(cfg["donor_id"], cfg["center_id"], cfg["port"], repos)
        )
    return agents
