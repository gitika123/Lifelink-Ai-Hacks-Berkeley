"""uAgents ``Model`` adapters for the LifeLink inter-agent message schemas.

The canonical schemas live in ``lifelink.agent_messages`` as plain dataclasses
so they can be used in direct mode and unit tests without any uAgents/pydantic
dependency. This module mirrors those dataclasses as ``uagents.Model``
subclasses (pydantic-based) so the agents can actually exchange messages over
the uAgents network in uAgents mode, and converts between the two
representations.

If ``uagents`` is not installed, importing this module raises ``ImportError`` —
the direct-mode demo and the test suite never import it.
"""

from __future__ import annotations

from typing import Any

try:
    from uagents import Model
    HAS_UAGENTS = True
except ImportError:
    HAS_UAGENTS = False
    Model = object  # type: ignore[assignment,misc]

from lifelink.agent_messages import (
    AcceptOffer,
    AllocationResultMessage,
    AuthorizePaymentMessage,
    CancelPaymentMessage,
    CheckoutReceiptMessage,
    CheckoutRequestMessage,
    CounterOffer,
    CustodyReceiptMessage,
    DiscoverCentersMessage,
    DiscoverCentersResponse,
    DispatchUnitMessage,
    DonorIntakeSubmission,
    DonorRegistered,
    DonorRequestMessage,
    DonorResponseMessage,
    FinalizeCaptureMessage,
    IntakeRejected,
    Offer,
    OfferAck,
    OfferRequestMessage,
    OfferResponseMessage,
    PaymentResultMessage,
    ReceiveUnitMessage,
    RejectOffer,
    RequestForQuote,
    RequestForwardMessage,
    TransportConfirmedMessage,
    TransportConfirmMessage,
    TransportQuoteRequestMessage,
    TransportQuoteResponseMessage,
    VerifyChainMessage,
    VerifyChainResultMessage,
    WeatherEnrichmentReport,
    WeatherEnrichmentRequest,
)


def _check_uagents() -> None:
    if not HAS_UAGENTS:
        raise ImportError(
            "uagents is not installed. Install with: pip install uagents\n"
            "Or run the demo in direct mode: python scripts/run_agent_demo.py --direct"
        )


# --------------------------------------------------------------------------- #
# Model definitions (mirror the dataclass field shapes)
# --------------------------------------------------------------------------- #

if HAS_UAGENTS:

    class RequestForwardModel(Model):
        order_id: str = ""
        raw_request: str = ""
        hospital_id: str = ""
        now_iso: str = ""

    class OfferRequestModel(Model):
        order_id: str = ""
        center_id: str = ""
        blood_type: str = ""
        units_needed: int = 0
        mode: str = "normal"
        deadline_iso: str = ""
        inventory_snapshot: list[dict[str, Any]] = []

    class OfferResponseModel(Model):
        order_id: str = ""
        center_id: str = ""
        skus: list[dict[str, Any]] = []
        can_use_donors: bool = False
        merchant_id: str = ""

    class CheckoutRequestModel(Model):
        order_id: str = ""
        center_id: str = ""
        allocation_id: str = ""
        skus: list[dict[str, Any]] = []
        total_amount: float = 0.0

    class CheckoutReceiptModel(Model):
        order_id: str = ""
        center_id: str = ""
        allocation_id: str = ""
        receipt: dict[str, Any] = {}
        status: str = "confirmed"

    class DonorRequestModel(Model):
        order_id: str = ""
        donor_id: str = ""
        center_id: str = ""
        blood_type: str = ""
        units_needed: int = 0
        deadline_iso: str = ""
        now_iso: str = ""

    class DonorResponseModel(Model):
        order_id: str = ""
        donor_id: str = ""
        center_id: str = ""
        eligible: bool = False
        auto_accepted: bool = False
        reasons: list[str] = []
        notification_id: str | None = None

    class DiscoverCentersModel(Model):
        order_id: str = ""
        blood_type: str = ""
        mode: str = "normal"

    class DiscoverCentersResponseModel(Model):
        order_id: str = ""
        center_ids: list[str] = []

    class AuthorizePaymentModel(Model):
        order_id: str = ""
        allocation_id: str = ""
        center_id: str = ""
        units: int = 0
        price_per_unit: float = 0.0
        source: str = "stock"

    class PaymentResultModel(Model):
        order_id: str = ""
        allocation_id: str = ""
        payment_id: str = ""
        authorized_amount: float = 0.0
        status: str = "authorized"
        fet_fee_id: str | None = None
        fet_fee_amount: float = 0.0

    class FinalizeCaptureModel(Model):
        order_id: str = ""
        allocation_id: str = ""
        verified_received_units: int = 0

    class CancelPaymentModel(Model):
        order_id: str = ""
        allocation_id: str = ""

    class DispatchUnitModel(Model):
        unit_id: str = ""
        order_id: str = ""
        signer_id: str = ""
        timestamp: str = ""

    class ReceiveUnitModel(Model):
        unit_id: str = ""
        order_id: str = ""
        signer_id: str = ""
        timestamp: str = ""
        dispatch_hash: str = ""

    class CustodyReceiptModel(Model):
        unit_id: str = ""
        order_id: str = ""
        stage: str = ""
        signer_id: str = ""
        timestamp: str = ""
        previous_hash: str | None = None
        hash: str = ""
        aevs_reference_id: str | None = None

    class VerifyChainModel(Model):
        unit_id: str = ""
        order_id: str = ""

    class VerifyChainResultModel(Model):
        unit_id: str = ""
        order_id: str = ""
        ok: bool = False
        reason: str | None = None

    class AllocationResultModel(Model):
        order_id: str = ""
        order_status: str = ""
        lines: list[dict[str, Any]] = []
        payments: list[dict[str, Any]] = []
        donor_decisions: list[dict[str, Any]] = []
        next_event: str | None = None

    # Issue 011 — hosted Center negotiation protocol models.
    class RequestForQuoteModel(Model):
        order_id: str = ""
        center_id: str = ""
        blood_type: str = ""
        units_needed: int = 0
        mode: str = "normal"
        deadline_iso: str = ""
        inventory_snapshot: list[dict[str, Any]] = []

    class OfferModel(Model):
        order_id: str = ""
        center_id: str = ""
        sku: str = ""
        blood_type: str = ""
        sla_tier: str = "normal"
        price_per_unit: float = 0.0
        eta_minutes: int = 0
        units_available: int = 0
        tested: bool = True
        merchant_id: str = ""
        valid_until_iso: str = ""

    class CounterOfferModel(Model):
        order_id: str = ""
        center_id: str = ""
        sku: str = ""
        proposed_price_per_unit: float = 0.0
        proposed_eta_minutes: int = 0

    class AcceptOfferModel(Model):
        order_id: str = ""
        center_id: str = ""
        sku: str = ""
        units: int = 0
        price_per_unit: float = 0.0
        eta_minutes: int = 0

    class RejectOfferModel(Model):
        order_id: str = ""
        center_id: str = ""
        reason: str = ""

    class OfferAckModel(Model):
        order_id: str = ""
        center_id: str = ""
        sku: str = ""
        status: str = ""
        receipt_id: str = ""

    # Issue 012 — Courier (cold-chain logistics) transport protocol models.
    class TransportQuoteRequestModel(Model):
        order_id: str = ""
        courier_id: str = ""
        units: int = 0
        pickup_center_id: str = ""
        delivery_hospital_id: str = ""
        deadline_iso: str = ""
        now_iso: str = ""

    class TransportQuoteResponseModel(Model):
        order_id: str = ""
        courier_id: str = ""
        quote_id: str = ""
        amount_fet: float = 0.0
        eta_minutes: int = 0
        accepted: bool = False
        reasons: list[str] = []

    class TransportConfirmModel(Model):
        order_id: str = ""
        courier_id: str = ""
        quote_id: str = ""
        units: int = 0

    class TransportConfirmedModel(Model):
        order_id: str = ""
        courier_id: str = ""
        quote_id: str = ""
        confirmed: bool = False
        receipt_id: str = ""

    # Issue 018 — premade Agentverse weather-agent enrichment protocol models.
    class WeatherEnrichmentRequestModel(Model):
        order_id: str = ""
        location: str = ""

    class WeatherEnrichmentReportModel(Model):
        order_id: str = ""
        location: str = ""
        conditions: str = ""
        temperature_c: float = 0.0
        wind_kph: float = 0.0
        precipitation_mm: float = 0.0
        delay_risk: str = "unknown"
        source_agent: str = ""

    # Issue 015 — Donor intake protocol models.
    class DonorIntakeSubmissionModel(Model):
        session_id: str = ""
        donor_blood_type: str = ""
        last_donation_date: str | None = None
        availability_window: str | None = None
        origin_lat: float | None = None
        origin_lng: float | None = None

    class DonorRegisteredModel(Model):
        session_id: str = ""
        donor_id: str = ""
        center_id: str = ""
        message: str = ""

    class IntakeRejectedModel(Model):
        session_id: str = ""
        reason: str = ""
        details: str | None = None

else:  # pragma: no cover - exercised only without uagents installed
    RequestForwardModel = None  # type: ignore[assignment,misc]
    OfferRequestModel = None  # type: ignore[assignment,misc]
    OfferResponseModel = None  # type: ignore[assignment,misc]
    CheckoutRequestModel = None  # type: ignore[assignment,misc]
    CheckoutReceiptModel = None  # type: ignore[assignment,misc]
    DonorRequestModel = None  # type: ignore[assignment,misc]
    DonorResponseModel = None  # type: ignore[assignment,misc]
    DiscoverCentersModel = None  # type: ignore[assignment,misc]
    DiscoverCentersResponseModel = None  # type: ignore[assignment,misc]
    AuthorizePaymentModel = None  # type: ignore[assignment,misc]
    PaymentResultModel = None  # type: ignore[assignment,misc]
    FinalizeCaptureModel = None  # type: ignore[assignment,misc]
    CancelPaymentModel = None  # type: ignore[assignment,misc]
    DispatchUnitModel = None  # type: ignore[assignment,misc]
    ReceiveUnitModel = None  # type: ignore[assignment,misc]
    CustodyReceiptModel = None  # type: ignore[assignment,misc]
    VerifyChainModel = None  # type: ignore[assignment,misc]
    VerifyChainResultModel = None  # type: ignore[assignment,misc]
    AllocationResultModel = None  # type: ignore[assignment,misc]
    RequestForQuoteModel = None  # type: ignore[assignment,misc]
    OfferModel = None  # type: ignore[assignment,misc]
    CounterOfferModel = None  # type: ignore[assignment,misc]
    AcceptOfferModel = None  # type: ignore[assignment,misc]
    RejectOfferModel = None  # type: ignore[assignment,misc]
    OfferAckModel = None  # type: ignore[assignment,misc]
    TransportQuoteRequestModel = None  # type: ignore[assignment,misc]
    TransportQuoteResponseModel = None  # type: ignore[assignment,misc]
    TransportConfirmModel = None  # type: ignore[assignment,misc]
    TransportConfirmedModel = None  # type: ignore[assignment,misc]
    WeatherEnrichmentRequestModel = None  # type: ignore[assignment,misc]
    WeatherEnrichmentReportModel = None  # type: ignore[assignment,misc]
    DonorIntakeSubmissionModel = None  # type: ignore[assignment,misc]
    DonorRegisteredModel = None  # type: ignore[assignment,misc]
    IntakeRejectedModel = None  # type: ignore[assignment,misc]


# --------------------------------------------------------------------------- #
# Conversions: dataclass <-> uagents.Model
# --------------------------------------------------------------------------- #

def _dc_to_model(dc, model_cls, fields):
    """Build a uagents.Model from a dataclass by copying the named fields."""
    return model_cls(**{f: getattr(dc, f) for f in fields})


def _model_to_dc(model, dc_cls, fields):
    """Build a dataclass from a uagents.Model by copying the named fields."""
    return dc_cls(**{f: getattr(model, f) for f in fields})


# RequestForward
def request_forward_to_model(msg: RequestForwardMessage) -> RequestForwardModel:
    _check_uagents()
    # raw_request may be a dict; the wire model expects a string. JSON-encode
    # structured requests so the model stays serializable.
    raw = msg.raw_request
    if not isinstance(raw, str):
        import json
        raw = json.dumps(raw)
    return RequestForwardModel(
        order_id=msg.order_id, raw_request=raw,
        hospital_id=msg.hospital_id, now_iso=msg.now_iso,
    )


# OfferRequest
OFFER_REQUEST_FIELDS = (
    "order_id", "center_id", "blood_type", "units_needed", "mode",
    "deadline_iso", "inventory_snapshot",
)


def offer_request_to_model(msg: OfferRequestMessage) -> OfferRequestModel:
    _check_uagents()
    return _dc_to_model(msg, OfferRequestModel, OFFER_REQUEST_FIELDS)


def offer_request_from_model(m: OfferRequestModel) -> OfferRequestMessage:
    return _model_to_dc(m, OfferRequestMessage, OFFER_REQUEST_FIELDS)


# OfferResponse
OFFER_RESPONSE_FIELDS = (
    "order_id", "center_id", "skus", "can_use_donors", "merchant_id",
)


def offer_response_to_model(msg: OfferResponseMessage) -> OfferResponseModel:
    _check_uagents()
    return _dc_to_model(msg, OfferResponseModel, OFFER_RESPONSE_FIELDS)


def offer_response_from_model(m: OfferResponseModel) -> OfferResponseMessage:
    return _model_to_dc(m, OfferResponseMessage, OFFER_RESPONSE_FIELDS)


# CheckoutRequest
CHECKOUT_REQUEST_FIELDS = (
    "order_id", "center_id", "allocation_id", "skus", "total_amount",
)


def checkout_request_to_model(msg: CheckoutRequestMessage) -> CheckoutRequestModel:
    _check_uagents()
    return _dc_to_model(msg, CheckoutRequestModel, CHECKOUT_REQUEST_FIELDS)


def checkout_request_from_model(m: CheckoutRequestModel) -> CheckoutRequestMessage:
    return _model_to_dc(m, CheckoutRequestMessage, CHECKOUT_REQUEST_FIELDS)


# CheckoutReceipt
CHECKOUT_RECEIPT_FIELDS = (
    "order_id", "center_id", "allocation_id", "receipt", "status",
)


def checkout_receipt_to_model(msg: CheckoutReceiptMessage) -> CheckoutReceiptModel:
    _check_uagents()
    return _dc_to_model(msg, CheckoutReceiptModel, CHECKOUT_RECEIPT_FIELDS)


def checkout_receipt_from_model(m: CheckoutReceiptModel) -> CheckoutReceiptMessage:
    return _model_to_dc(m, CheckoutReceiptMessage, CHECKOUT_RECEIPT_FIELDS)


# DonorRequest
DONOR_REQUEST_FIELDS = (
    "order_id", "donor_id", "center_id", "blood_type",
    "units_needed", "deadline_iso", "now_iso",
)


def donor_request_to_model(msg: DonorRequestMessage) -> DonorRequestModel:
    _check_uagents()
    return _dc_to_model(msg, DonorRequestModel, DONOR_REQUEST_FIELDS)


def donor_request_from_model(m: DonorRequestModel) -> DonorRequestMessage:
    return _model_to_dc(m, DonorRequestMessage, DONOR_REQUEST_FIELDS)


# DonorResponse
DONOR_RESPONSE_FIELDS = (
    "order_id", "donor_id", "center_id", "eligible",
    "auto_accepted", "reasons", "notification_id",
)


def donor_response_to_model(msg: DonorResponseMessage) -> DonorResponseModel:
    _check_uagents()
    return _dc_to_model(msg, DonorResponseModel, DONOR_RESPONSE_FIELDS)


def donor_response_from_model(m: DonorResponseModel) -> DonorResponseMessage:
    return _model_to_dc(m, DonorResponseMessage, DONOR_RESPONSE_FIELDS)


# DiscoverCenters
DISCOVER_FIELDS = ("order_id", "blood_type", "mode")


def discover_centers_to_model(msg: DiscoverCentersMessage) -> DiscoverCentersModel:
    _check_uagents()
    return _dc_to_model(msg, DiscoverCentersModel, DISCOVER_FIELDS)


def discover_centers_from_model(m: DiscoverCentersModel) -> DiscoverCentersMessage:
    return _model_to_dc(m, DiscoverCentersMessage, DISCOVER_FIELDS)


# DiscoverCentersResponse
DISCOVER_RESPONSE_FIELDS = ("order_id", "center_ids")


def discover_response_to_model(msg: DiscoverCentersResponse) -> DiscoverCentersResponseModel:
    _check_uagents()
    return _dc_to_model(msg, DiscoverCentersResponseModel, DISCOVER_RESPONSE_FIELDS)


def discover_response_from_model(m: DiscoverCentersResponseModel) -> DiscoverCentersResponse:
    return _model_to_dc(m, DiscoverCentersResponse, DISCOVER_RESPONSE_FIELDS)


# AuthorizePayment
AUTHORIZE_FIELDS = (
    "order_id", "allocation_id", "center_id", "units",
    "price_per_unit", "source",
)


def authorize_payment_to_model(msg: AuthorizePaymentMessage) -> AuthorizePaymentModel:
    _check_uagents()
    return _dc_to_model(msg, AuthorizePaymentModel, AUTHORIZE_FIELDS)


def authorize_payment_from_model(m: AuthorizePaymentModel) -> AuthorizePaymentMessage:
    return _model_to_dc(m, AuthorizePaymentMessage, AUTHORIZE_FIELDS)


# PaymentResult
PAYMENT_RESULT_FIELDS = (
    "order_id", "allocation_id", "payment_id", "authorized_amount",
    "status", "fet_fee_id", "fet_fee_amount",
)


def payment_result_to_model(msg: PaymentResultMessage) -> PaymentResultModel:
    _check_uagents()
    return _dc_to_model(msg, PaymentResultModel, PAYMENT_RESULT_FIELDS)


def payment_result_from_model(m: PaymentResultModel) -> PaymentResultMessage:
    return _model_to_dc(m, PaymentResultMessage, PAYMENT_RESULT_FIELDS)


# FinalizeCapture
FINALIZE_FIELDS = ("order_id", "allocation_id", "verified_received_units")


def finalize_capture_to_model(msg: FinalizeCaptureMessage) -> FinalizeCaptureModel:
    _check_uagents()
    return _dc_to_model(msg, FinalizeCaptureModel, FINALIZE_FIELDS)


def finalize_capture_from_model(m: FinalizeCaptureModel) -> FinalizeCaptureMessage:
    return _model_to_dc(m, FinalizeCaptureMessage, FINALIZE_FIELDS)


# CancelPayment
CANCEL_FIELDS = ("order_id", "allocation_id")


def cancel_payment_to_model(msg: CancelPaymentMessage) -> CancelPaymentModel:
    _check_uagents()
    return _dc_to_model(msg, CancelPaymentModel, CANCEL_FIELDS)


def cancel_payment_from_model(m: CancelPaymentModel) -> CancelPaymentMessage:
    return _model_to_dc(m, CancelPaymentMessage, CANCEL_FIELDS)


# DispatchUnit
DISPATCH_FIELDS = ("unit_id", "order_id", "signer_id", "timestamp")


def dispatch_unit_to_model(msg: DispatchUnitMessage) -> DispatchUnitModel:
    _check_uagents()
    return _dc_to_model(msg, DispatchUnitModel, DISPATCH_FIELDS)


def dispatch_unit_from_model(m: DispatchUnitModel) -> DispatchUnitMessage:
    return _model_to_dc(m, DispatchUnitMessage, DISPATCH_FIELDS)


# ReceiveUnit
RECEIVE_FIELDS = ("unit_id", "order_id", "signer_id", "timestamp", "dispatch_hash")


def receive_unit_to_model(msg: ReceiveUnitMessage) -> ReceiveUnitModel:
    _check_uagents()
    return _dc_to_model(msg, ReceiveUnitModel, RECEIVE_FIELDS)


def receive_unit_from_model(m: ReceiveUnitModel) -> ReceiveUnitMessage:
    return _model_to_dc(m, ReceiveUnitMessage, RECEIVE_FIELDS)


# CustodyReceipt
CUSTODY_RECEIPT_FIELDS = (
    "unit_id", "order_id", "stage", "signer_id", "timestamp",
    "previous_hash", "hash", "aevs_reference_id",
)


def custody_receipt_to_model(msg: CustodyReceiptMessage) -> CustodyReceiptModel:
    _check_uagents()
    return _dc_to_model(msg, CustodyReceiptModel, CUSTODY_RECEIPT_FIELDS)


def custody_receipt_from_model(m: CustodyReceiptModel) -> CustodyReceiptMessage:
    return _model_to_dc(m, CustodyReceiptMessage, CUSTODY_RECEIPT_FIELDS)


# VerifyChain
VERIFY_FIELDS = ("unit_id", "order_id")


def verify_chain_to_model(msg: VerifyChainMessage) -> VerifyChainModel:
    _check_uagents()
    return _dc_to_model(msg, VerifyChainModel, VERIFY_FIELDS)


def verify_chain_from_model(m: VerifyChainModel) -> VerifyChainMessage:
    return _model_to_dc(m, VerifyChainMessage, VERIFY_FIELDS)


# VerifyChainResult
VERIFY_RESULT_FIELDS = ("unit_id", "order_id", "ok", "reason")


def verify_chain_result_to_model(msg: VerifyChainResultMessage) -> VerifyChainResultModel:
    _check_uagents()
    return _dc_to_model(msg, VerifyChainResultModel, VERIFY_RESULT_FIELDS)


def verify_chain_result_from_model(m: VerifyChainResultModel) -> VerifyChainResultMessage:
    return _model_to_dc(m, VerifyChainResultMessage, VERIFY_RESULT_FIELDS)


# AllocationResult
ALLOCATION_RESULT_FIELDS = (
    "order_id", "order_status", "lines", "payments",
    "donor_decisions", "next_event",
)


def allocation_result_to_model(msg: AllocationResultMessage) -> AllocationResultModel:
    _check_uagents()
    return _dc_to_model(msg, AllocationResultModel, ALLOCATION_RESULT_FIELDS)


def allocation_result_from_model(m: AllocationResultModel) -> AllocationResultMessage:
    return _model_to_dc(m, AllocationResultMessage, ALLOCATION_RESULT_FIELDS)


# --------------------------------------------------------------------------- #
# Issue 011 — hosted Center negotiation protocol conversions
# --------------------------------------------------------------------------- #

# RequestForQuote
RFQ_FIELDS = (
    "order_id", "center_id", "blood_type", "units_needed", "mode",
    "deadline_iso", "inventory_snapshot",
)


def request_for_quote_to_model(msg: RequestForQuote) -> RequestForQuoteModel:
    _check_uagents()
    return _dc_to_model(msg, RequestForQuoteModel, RFQ_FIELDS)


def request_for_quote_from_model(m: RequestForQuoteModel) -> RequestForQuote:
    return _model_to_dc(m, RequestForQuote, RFQ_FIELDS)


# Offer
OFFER_FIELDS = (
    "order_id", "center_id", "sku", "blood_type", "sla_tier",
    "price_per_unit", "eta_minutes", "units_available", "tested",
    "merchant_id", "valid_until_iso",
)


def offer_to_model(msg: Offer) -> OfferModel:
    _check_uagents()
    return _dc_to_model(msg, OfferModel, OFFER_FIELDS)


def offer_from_model(m: OfferModel) -> Offer:
    return _model_to_dc(m, Offer, OFFER_FIELDS)


# CounterOffer
COUNTER_OFFER_FIELDS = (
    "order_id", "center_id", "sku",
    "proposed_price_per_unit", "proposed_eta_minutes",
)


def counter_offer_to_model(msg: CounterOffer) -> CounterOfferModel:
    _check_uagents()
    return _dc_to_model(msg, CounterOfferModel, COUNTER_OFFER_FIELDS)


def counter_offer_from_model(m: CounterOfferModel) -> CounterOffer:
    return _model_to_dc(m, CounterOffer, COUNTER_OFFER_FIELDS)


# AcceptOffer
ACCEPT_OFFER_FIELDS = (
    "order_id", "center_id", "sku", "units",
    "price_per_unit", "eta_minutes",
)


def accept_offer_to_model(msg: AcceptOffer) -> AcceptOfferModel:
    _check_uagents()
    return _dc_to_model(msg, AcceptOfferModel, ACCEPT_OFFER_FIELDS)


def accept_offer_from_model(m: AcceptOfferModel) -> AcceptOffer:
    return _model_to_dc(m, AcceptOffer, ACCEPT_OFFER_FIELDS)


# RejectOffer
REJECT_OFFER_FIELDS = ("order_id", "center_id", "reason")


def reject_offer_to_model(msg: RejectOffer) -> RejectOfferModel:
    _check_uagents()
    return _dc_to_model(msg, RejectOfferModel, REJECT_OFFER_FIELDS)


def reject_offer_from_model(m: RejectOfferModel) -> RejectOffer:
    return _model_to_dc(m, RejectOffer, REJECT_OFFER_FIELDS)


# OfferAck
OFFER_ACK_FIELDS = ("order_id", "center_id", "sku", "status", "receipt_id")


def offer_ack_to_model(msg: OfferAck) -> OfferAckModel:
    _check_uagents()
    return _dc_to_model(msg, OfferAckModel, OFFER_ACK_FIELDS)


def offer_ack_from_model(m: OfferAckModel) -> OfferAck:
    return _model_to_dc(m, OfferAck, OFFER_ACK_FIELDS)


# --------------------------------------------------------------------------- #
# Issue 012 — Courier transport protocol conversions
# --------------------------------------------------------------------------- #

# TransportQuoteRequest
TRANSPORT_QUOTE_REQUEST_FIELDS = (
    "order_id", "courier_id", "units", "pickup_center_id",
    "delivery_hospital_id", "deadline_iso", "now_iso",
)


def transport_quote_request_to_model(
    msg: TransportQuoteRequestMessage,
) -> TransportQuoteRequestModel:
    _check_uagents()
    return _dc_to_model(msg, TransportQuoteRequestModel, TRANSPORT_QUOTE_REQUEST_FIELDS)


def transport_quote_request_from_model(
    m: TransportQuoteRequestModel,
) -> TransportQuoteRequestMessage:
    return _model_to_dc(m, TransportQuoteRequestMessage, TRANSPORT_QUOTE_REQUEST_FIELDS)


# TransportQuoteResponse
TRANSPORT_QUOTE_RESPONSE_FIELDS = (
    "order_id", "courier_id", "quote_id", "amount_fet",
    "eta_minutes", "accepted", "reasons",
)


def transport_quote_response_to_model(
    msg: TransportQuoteResponseMessage,
) -> TransportQuoteResponseModel:
    _check_uagents()
    return _dc_to_model(msg, TransportQuoteResponseModel, TRANSPORT_QUOTE_RESPONSE_FIELDS)


def transport_quote_response_from_model(
    m: TransportQuoteResponseModel,
) -> TransportQuoteResponseMessage:
    return _model_to_dc(m, TransportQuoteResponseMessage, TRANSPORT_QUOTE_RESPONSE_FIELDS)


# TransportConfirm
TRANSPORT_CONFIRM_FIELDS = ("order_id", "courier_id", "quote_id", "units")


def transport_confirm_to_model(msg: TransportConfirmMessage) -> TransportConfirmModel:
    _check_uagents()
    return _dc_to_model(msg, TransportConfirmModel, TRANSPORT_CONFIRM_FIELDS)


def transport_confirm_from_model(m: TransportConfirmModel) -> TransportConfirmMessage:
    return _model_to_dc(m, TransportConfirmMessage, TRANSPORT_CONFIRM_FIELDS)


# TransportConfirmed
TRANSPORT_CONFIRMED_FIELDS = (
    "order_id", "courier_id", "quote_id", "confirmed", "receipt_id",
)


def transport_confirmed_to_model(
    msg: TransportConfirmedMessage,
) -> TransportConfirmedModel:
    _check_uagents()
    return _dc_to_model(msg, TransportConfirmedModel, TRANSPORT_CONFIRMED_FIELDS)


def transport_confirmed_from_model(
    m: TransportConfirmedModel,
) -> TransportConfirmedMessage:
    return _model_to_dc(m, TransportConfirmedMessage, TRANSPORT_CONFIRMED_FIELDS)


# --------------------------------------------------------------------------- #
# Issue 018 — premade Agentverse weather-agent enrichment protocol conversions
# --------------------------------------------------------------------------- #

# WeatherEnrichmentRequest
WEATHER_REQUEST_FIELDS = ("order_id", "location")


def weather_enrichment_request_to_model(
    msg: WeatherEnrichmentRequest,
) -> WeatherEnrichmentRequestModel:
    _check_uagents()
    return _dc_to_model(msg, WeatherEnrichmentRequestModel, WEATHER_REQUEST_FIELDS)


def weather_enrichment_request_from_model(
    m: WeatherEnrichmentRequestModel,
) -> WeatherEnrichmentRequest:
    return _model_to_dc(m, WeatherEnrichmentRequest, WEATHER_REQUEST_FIELDS)


# WeatherEnrichmentReport
WEATHER_REPORT_FIELDS = (
    "order_id", "location", "conditions", "temperature_c",
    "wind_kph", "precipitation_mm", "delay_risk", "source_agent",
)


def weather_enrichment_report_to_model(
    msg: WeatherEnrichmentReport,
) -> WeatherEnrichmentReportModel:
    _check_uagents()
    return _dc_to_model(msg, WeatherEnrichmentReportModel, WEATHER_REPORT_FIELDS)


def weather_enrichment_report_from_model(
    m: WeatherEnrichmentReportModel,
) -> WeatherEnrichmentReport:
    return _model_to_dc(m, WeatherEnrichmentReport, WEATHER_REPORT_FIELDS)


# --------------------------------------------------------------------------- #
# Issue 015 — Donor intake protocol conversions
# --------------------------------------------------------------------------- #

# DonorIntakeSubmission
INTAKE_SUBMISSION_FIELDS = (
    "session_id", "donor_blood_type", "last_donation_date",
    "availability_window", "origin_lat", "origin_lng",
)


def donor_intake_submission_to_model(
    msg: DonorIntakeSubmission,
) -> DonorIntakeSubmissionModel:
    _check_uagents()
    return _dc_to_model(msg, DonorIntakeSubmissionModel, INTAKE_SUBMISSION_FIELDS)


def donor_intake_submission_from_model(
    m: DonorIntakeSubmissionModel,
) -> DonorIntakeSubmission:
    return _model_to_dc(m, DonorIntakeSubmission, INTAKE_SUBMISSION_FIELDS)


# DonorRegistered
DONOR_REGISTERED_FIELDS = ("session_id", "donor_id", "center_id", "message")


def donor_registered_to_model(
    msg: DonorRegistered,
) -> DonorRegisteredModel:
    _check_uagents()
    return _dc_to_model(msg, DonorRegisteredModel, DONOR_REGISTERED_FIELDS)


def donor_registered_from_model(
    m: DonorRegisteredModel,
) -> DonorRegistered:
    return _model_to_dc(m, DonorRegistered, DONOR_REGISTERED_FIELDS)


# IntakeRejected
INTAKE_REJECTED_FIELDS = ("session_id", "reason", "details")


def intake_rejected_to_model(
    msg: IntakeRejected,
) -> IntakeRejectedModel:
    _check_uagents()
    return _dc_to_model(msg, IntakeRejectedModel, INTAKE_REJECTED_FIELDS)


def intake_rejected_from_model(
    m: IntakeRejectedModel,
) -> IntakeRejected:
    return _model_to_dc(m, IntakeRejected, INTAKE_REJECTED_FIELDS)
