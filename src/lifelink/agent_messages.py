"""Stable message schemas for uAgents inter-agent communication.

These dataclasses define the wire format for messages exchanged between
LifeLink agents (Hospital, Orchestrator, Center, Donor, Payment, Custody,
Discovery). They are plain dataclasses (no uAgents/pydantic dependency) so
they can be used both as uAgents message models (via ``uagents.Model`` adapter)
and as direct call args in the fallback direct-mode script.

Each message has a ``msg_type`` class attribute that identifies the message
type on the wire.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class RequestForwardMessage:
    """Hospital -> Orchestrator: forward a normalized or raw blood request."""

    msg_type: str = "request_forward"
    order_id: str = ""
    raw_request: str | dict = ""
    hospital_id: str = ""
    now_iso: str = ""


@dataclass
class OfferRequestMessage:
    """Orchestrator -> Center: request UCP-style offers with an inventory snapshot.

    The ``inventory_snapshot`` is a list of dicts representing available tested
    inventory units for the requested blood type at this center.
    """

    msg_type: str = "offer_request"
    order_id: str = ""
    center_id: str = ""
    blood_type: str = ""
    units_needed: int = 0
    mode: str = "normal"
    deadline_iso: str = ""
    inventory_snapshot: list[dict] = field(default_factory=list)


@dataclass
class OfferResponseMessage:
    """Center -> Orchestrator: return UCP-style offer SKUs."""

    msg_type: str = "offer_response"
    order_id: str = ""
    center_id: str = ""
    skus: list[dict] = field(default_factory=list)
    can_use_donors: bool = False
    merchant_id: str = ""


@dataclass
class CheckoutRequestMessage:
    """Orchestrator -> Center: request UCP checkout for selected SKUs."""

    msg_type: str = "checkout_request"
    order_id: str = ""
    center_id: str = ""
    allocation_id: str = ""
    skus: list[dict] = field(default_factory=list)
    total_amount: float = 0.0


@dataclass
class CheckoutReceiptMessage:
    """Center -> Orchestrator: return UCP checkout receipt."""

    msg_type: str = "checkout_receipt"
    order_id: str = ""
    center_id: str = ""
    allocation_id: str = ""
    receipt: dict = field(default_factory=dict)
    status: str = "confirmed"


@dataclass
class DonorRequestMessage:
    """Orchestrator -> Donor Personal Agent: ask to accept a fresh-donation invite."""

    msg_type: str = "donor_request"
    order_id: str = ""
    donor_id: str = ""
    center_id: str = ""
    blood_type: str = ""
    units_needed: int = 0
    deadline_iso: str = ""
    now_iso: str = ""


@dataclass
class DonorResponseMessage:
    """Donor Personal Agent -> Orchestrator: accept/decline decision."""

    msg_type: str = "donor_response"
    order_id: str = ""
    donor_id: str = ""
    center_id: str = ""
    eligible: bool = False
    auto_accepted: bool = False
    reasons: list[str] = field(default_factory=list)
    notification_id: str | None = None


@dataclass
class DiscoverCentersMessage:
    """Orchestrator -> Discovery: discover candidate centers for a request."""

    msg_type: str = "discover_centers"
    order_id: str = ""
    blood_type: str = ""
    mode: str = "normal"


@dataclass
class DiscoverCentersResponse:
    """Discovery -> Orchestrator: list of candidate center IDs."""

    msg_type: str = "discover_centers_response"
    order_id: str = ""
    center_ids: list[str] = field(default_factory=list)


@dataclass
class AuthorizePaymentMessage:
    """Orchestrator -> Payment Agent: authorize a Stripe PaymentIntent for an allocation."""

    msg_type: str = "authorize_payment"
    order_id: str = ""
    allocation_id: str = ""
    center_id: str = ""
    units: int = 0
    price_per_unit: float = 0.0
    source: str = "stock"


@dataclass
class PaymentResultMessage:
    """Payment Agent -> Orchestrator: payment authorization result."""

    msg_type: str = "payment_result"
    order_id: str = ""
    allocation_id: str = ""
    payment_id: str = ""
    authorized_amount: float = 0.0
    status: str = "authorized"
    fet_fee_id: str | None = None
    fet_fee_amount: float = 0.0


@dataclass
class FinalizeCaptureMessage:
    """Orchestrator -> Payment Agent: finalize capture for verified received units."""

    msg_type: str = "finalize_capture"
    order_id: str = ""
    allocation_id: str = ""
    verified_received_units: int = 0


@dataclass
class CancelPaymentMessage:
    """Orchestrator -> Payment Agent: cancel/void an authorized payment."""

    msg_type: str = "cancel_payment"
    order_id: str = ""
    allocation_id: str = ""


@dataclass
class DispatchUnitMessage:
    """Orchestrator -> Custody Agent: dispatch a unit from a center."""

    msg_type: str = "dispatch_unit"
    unit_id: str = ""
    order_id: str = ""
    signer_id: str = ""
    timestamp: str = ""


@dataclass
class ReceiveUnitMessage:
    """Orchestrator -> Custody Agent: receive a unit at the hospital."""

    msg_type: str = "receive_unit"
    unit_id: str = ""
    order_id: str = ""
    signer_id: str = ""
    timestamp: str = ""
    dispatch_hash: str = ""


@dataclass
class CustodyReceiptMessage:
    """Custody Agent -> Orchestrator: a custody receipt (dispatch or receive)."""

    msg_type: str = "custody_receipt"
    unit_id: str = ""
    order_id: str = ""
    stage: str = ""  # "dispatch" | "receive"
    signer_id: str = ""
    timestamp: str = ""
    previous_hash: str | None = None
    hash: str = ""
    aevs_reference_id: str | None = None


@dataclass
class VerifyChainMessage:
    """Orchestrator -> Custody Agent: verify a custody chain for a unit."""

    msg_type: str = "verify_chain"
    unit_id: str = ""
    order_id: str = ""


@dataclass
class VerifyChainResultMessage:
    """Custody Agent -> Orchestrator: chain verification result."""

    msg_type: str = "verify_chain_result"
    unit_id: str = ""
    order_id: str = ""
    ok: bool = False
    reason: str | None = None


@dataclass
class AllocationResultMessage:
    """Orchestrator -> Hospital: final allocation result for the order."""

    msg_type: str = "allocation_result"
    order_id: str = ""
    order_status: str = ""
    lines: list[dict] = field(default_factory=list)
    payments: list[dict] = field(default_factory=list)
    donor_decisions: list[dict] = field(default_factory=list)
    next_event: str | None = None


# --------------------------------------------------------------------------- #
# Issue 011 — Hosted Center negotiation protocol (RFQ -> Offer -> Accept/Reject)
# --------------------------------------------------------------------------- #
#
# These are the genuine uAgent-to-uAgent negotiation messages exchanged between
# the Orchestrator/Hospital and the hosted Center agents over the uAgents bus
# (local Bureau for the demo; Agentverse/Almanac when hosted). They are distinct
# from the older ``OfferRequestMessage``/``OfferResponseMessage`` pair, which the
# in-process fallback path keeps using so existing behavior stays unchanged.
#
# Round-trip:
#   Orchestrator -- RequestForQuote --> Center
#   Center       -- Offer (one per SKU) --> Orchestrator
#   Orchestrator -- CounterOffer? --> Center  (optional, rule-based MVP skips it)
#   Center       -- Offer (revised) --> Orchestrator
#   Orchestrator -- AcceptOffer | RejectOffer --> Center
#   Center       -- OfferAck --> Orchestrator


@dataclass
class RequestForQuote:
    """Orchestrator -> Center: request a UCP-style quote for one blood request.

    Carries an inventory snapshot so the hosted Center Agent can build offers
    without owning mutable inventory state (the Orchestrator remains the state
    authority, per the PRD).
    """

    msg_type: str = "request_for_quote"
    order_id: str = ""
    center_id: str = ""
    blood_type: str = ""
    units_needed: int = 0
    mode: str = "normal"  # "normal" | "emergency"
    deadline_iso: str = ""
    inventory_snapshot: list[dict] = field(default_factory=list)


@dataclass
class Offer:
    """Center -> Orchestrator: one UCP-style offer SKU in reply to an RFQ.

    A Center sends one ``Offer`` per eligible SKU (normal / quick / fresh) so the
    Orchestrator can run a deterministic selection across all of them.
    """

    msg_type: str = "offer"
    order_id: str = ""
    center_id: str = ""
    sku: str = ""
    blood_type: str = ""
    sla_tier: str = "normal"  # SLATier value
    price_per_unit: float = 0.0
    eta_minutes: int = 0
    units_available: int = 0
    tested: bool = True
    merchant_id: str = ""
    valid_until_iso: str = ""


@dataclass
class CounterOffer:
    """Orchestrator -> Center: optional revised price/ETA proposal.

    The rule-based MVP negotiation does not send counter-offers (selection is
    deterministic over the received Offers), but the model is defined so the
    LLM-driven negotiation (Issue 020) can extend the protocol without changing
    the wire format.
    """

    msg_type: str = "counter_offer"
    order_id: str = ""
    center_id: str = ""
    sku: str = ""
    proposed_price_per_unit: float = 0.0
    proposed_eta_minutes: int = 0


@dataclass
class AcceptOffer:
    """Orchestrator -> Center: accept a specific offer SKU for an allocation."""

    msg_type: str = "accept_offer"
    order_id: str = ""
    center_id: str = ""
    sku: str = ""
    units: int = 0
    price_per_unit: float = 0.0
    eta_minutes: int = 0


@dataclass
class RejectOffer:
    """Orchestrator -> Center: reject a center's offer(s) for an order."""

    msg_type: str = "reject_offer"
    order_id: str = ""
    center_id: str = ""
    reason: str = ""


@dataclass
class OfferAck:
    """Center -> Orchestrator: acknowledge an Accept/Reject for bookkeeping."""

    msg_type: str = "offer_ack"
    order_id: str = ""
    center_id: str = ""
    sku: str = ""
    status: str = ""  # "accepted" | "rejected"
    receipt_id: str = ""


# --------------------------------------------------------------------------- #
# Courier (cold-chain logistics) agent messages — Issue 012
#
# The Hospital/Orchestrator asks a Courier agent to quote a transport job for
# allocated blood units, then confirms it. On confirmation the Hospital sends a
# small testnet FET payment to the Courier for the logistics service (NOT a
# donor payment — blood donation stays free and voluntary).
# --------------------------------------------------------------------------- #


@dataclass
class TransportQuoteRequestMessage:
    """Hospital/Orchestrator -> Courier: request a transport quote for units."""

    msg_type: str = "transport_quote_request"
    order_id: str = ""
    courier_id: str = ""
    units: int = 0
    pickup_center_id: str = ""
    delivery_hospital_id: str = ""
    deadline_iso: str = ""
    now_iso: str = ""


@dataclass
class TransportQuoteResponseMessage:
    """Courier -> Hospital/Orchestrator: transport quote (FET amount + ETA)."""

    msg_type: str = "transport_quote_response"
    order_id: str = ""
    courier_id: str = ""
    quote_id: str = ""
    amount_fet: float = 0.0
    eta_minutes: int = 0
    accepted: bool = False
    reasons: list[str] = field(default_factory=list)


@dataclass
class TransportConfirmMessage:
    """Hospital/Orchestrator -> Courier: confirm a quoted transport job."""

    msg_type: str = "transport_confirm"
    order_id: str = ""
    courier_id: str = ""
    quote_id: str = ""
    units: int = 0


@dataclass
class TransportConfirmedMessage:
    """Courier -> Hospital/Orchestrator: transport job confirmed."""

    msg_type: str = "transport_confirmed"
    order_id: str = ""
    courier_id: str = ""
    quote_id: str = ""
    confirmed: bool = False
    receipt_id: str = ""


# --------------------------------------------------------------------------- #
# Premade Agentverse agent enrichment — Issue 018
#
# LifeLink calls out to a premade Agentverse marketplace agent (a weather agent
# for courier/logistics ETA enrichment) as a supplementary, off-critical-path
# step. The request/response are plain dataclasses so the in-process/offline
# demo and the unit tests never need uAgents. The uAgents ``Model`` mirrors live
# in ``agents.uagents_models``; the real ``ctx.send`` round-trip lives in
# ``agents.premade_enrichment``.
#
# Round-trip:
#   LifeLink caller -- WeatherEnrichmentRequest --> premade weather agent
#   premade agent   -- WeatherEnrichmentReport  --> LifeLink caller
# --------------------------------------------------------------------------- #


@dataclass
class WeatherEnrichmentRequest:
    """LifeLink -> premade Agentverse weather agent: ask for a weather report.

    Carries the courier pickup ``location`` (free text, e.g. a city or
    ``"lat,lng"``) so the premade agent can return conditions relevant to the
    cold-chain transport leg. ``order_id`` is echoed for traceability only; the
    premade agent does not need to know LifeLink state.
    """

    msg_type: str = "weather_enrichment_request"
    order_id: str = ""
    location: str = ""


@dataclass
class WeatherEnrichmentReport:
    """Premade Agentverse weather agent -> LifeLink: a weather report.

    The fields are deliberately generic so any weather-style marketplace agent
    can populate them. ``delay_risk`` is the premade agent's qualitative
    transport-delay assessment (``"low"`` / ``"moderate"`` / ``"high"``);
    ``source_agent`` records which marketplace agent answered (address or name)
    so the enrichment can be clearly labeled in the chat/dashboard.
    """

    msg_type: str = "weather_enrichment_report"
    order_id: str = ""
    location: str = ""
    conditions: str = ""
    temperature_c: float = 0.0
    wind_kph: float = 0.0
    precipitation_mm: float = 0.0
    delay_risk: str = "unknown"
    source_agent: str = ""


# --------------------------------------------------------------------------- #
# Issue 015 — Donor Personal Agent intake protocol
#
# Donor onboarding intake Q&A between the Donor Personal Agent and the chosen
# Center agent. The Donor agent sends an intake submission with the donor's
# information, and the Center agent validates, persists the donor record,
# and replies with registration confirmation or rejection.
#
# Round-trip:
#   Donor Agent -- DonorIntakeSubmission --> Center Agent
#   Center Agent -- DonorRegistered | IntakeRejected --> Donor Agent
# --------------------------------------------------------------------------- #


@dataclass
class DonorIntakeSubmission:
    """Donor Personal Agent -> Center Agent: submit donor intake information.

    Carries the donor's blood type, last donation date, availability window,
    and origin coordinates for eligibility validation. The Center agent validates
    eligibility basics, persists a new Donor record associated with that center,
    and replies with confirmation or rejection.
    """

    msg_type: str = "donor_intake_submission"
    session_id: str = ""
    donor_blood_type: str = ""
    last_donation_date: str | None = None
    availability_window: str | None = None
    origin_lat: float | None = None
    origin_lng: float | None = None


@dataclass
class DonorRegistered:
    """Center Agent -> Donor Personal Agent: confirm successful donor registration.

    Includes the newly assigned donor ID and the center ID for confirmation in
    the donor chat. The donor record is now persisted at the center.
    """

    msg_type: str = "donor_registered"
    session_id: str = ""
    donor_id: str = ""
    center_id: str = ""
    message: str = ""


@dataclass
class IntakeRejected:
    """Center Agent -> Donor Personal Agent: reject intake submission.

    Includes a reason for rejection (e.g., eligibility failure, validation error)
    so the donor can retry or contact support.
    """

    msg_type: str = "intake_rejected"
    session_id: str = ""
    reason: str = ""
    details: str | None = None


# --------------------------------------------------------------------------- #
# Issue 033 — Agent-to-Agent Conversation (LLM-native agents)
# --------------------------------------------------------------------------- #


@dataclass
class AgentConversation:
    """Generic agent-to-agent conversation message for LLM-native agents.

    Used for natural language conversations between Hospital, Center, and Donor
    agents when LLM mode is enabled. Supports multi-turn dialogues with bounded
    exchanges and time limits.
    """

    msg_type: str = "agent_conversation"
    conversation_id: str = ""
    sender_role: str = ""  # "user" | "agent" | "tool"
    sender_id: str = ""
    text: str = ""
    order_id: str = ""
    done: bool = False
