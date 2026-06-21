"""LifeLink pure domain foundation.

Public, deterministic building blocks imported by Issues 002-007. Nothing here
touches MongoDB, Stripe, ASI:One, Agentverse, or the network.
"""

from __future__ import annotations

from .allocation import allocate_emergency, allocate_normal
from .compatibility import compatible_donor_types, is_compatible
from .constants import (
    COURIER_BASE_FEE_FET,
    COURIER_DEFAULT_ETA_MINUTES,
    COURIER_PER_UNIT_FEE_FET,
    FET_FACILITATION_FEE_RATE,
    SAFETY_BUFFER_HOURS,
    SUPPORTED_COMPONENTS,
    TESTING_LEAD_HOURS,
    WHOLE_BLOOD_INTERVAL_DAYS,
)
from .custody import (
    VerificationResult,
    compute_receipt_hash,
    dispatch_unit,
    receive_unit,
    verify_chain,
)
from .eligibility import EligibilityResult, check_eligibility
from .enums import (
    AllocationSource,
    AllocationStatus,
    BloodType,
    Component,
    InventoryState,
    OrderMode,
    OrderStatus,
    PaymentStatus,
    ReceiptStage,
    ReserveEvent,
    SLATier,
    UnitLifecycleState,
)
from .ids import (
    ALLOCATION_ID_RE,
    ORDER_ID_RE,
    IdGenerator,
    center_code,
    hospital_code,
    is_canonical_order_id,
    order_seq,
)
from .models import (
    Allocation,
    AllocationLine,
    BloodRequest,
    Center,
    CenterCandidate,
    CenterOffer,
    CustodyReceipt,
    Donor,
    EmergencyAllocationResult,
    Event,
    FetFee,
    Hospital,
    InventoryUnit,
    NormalAllocationResult,
    Notification,
    OfferSku,
    Order,
    Payment,
    ReserveHedge,
    UcpCheckout,
    UnitLifecycle,
)
from .normalization import (
    NormalizationError,
    normalize_request,
    normalize_structured_request,
    normalize_text_request,
)
from .payments import (
    PaymentMath,
    authorized_amount,
    compute_payment,
    courier_transport_fee,
    fet_facilitation_fee,
    final_capture_amount,
    remainder_to_void,
)
from .reserve import InvalidTransition, apply_reserve_event, commit, reserve

__all__ = [
    # constants
    "WHOLE_BLOOD_INTERVAL_DAYS",
    "TESTING_LEAD_HOURS",
    "SAFETY_BUFFER_HOURS",
    "FET_FACILITATION_FEE_RATE",
    "SUPPORTED_COMPONENTS",
    "COURIER_BASE_FEE_FET",
    "COURIER_PER_UNIT_FEE_FET",
    "COURIER_DEFAULT_ETA_MINUTES",
    # enums
    "BloodType",
    "Component",
    "OrderMode",
    "SLATier",
    "AllocationSource",
    "InventoryState",
    "UnitLifecycleState",
    "ReserveEvent",
    "ReceiptStage",
    "PaymentStatus",
    "OrderStatus",
    "AllocationStatus",
    # models
    "BloodRequest",
    "Hospital",
    "Center",
    "Donor",
    "InventoryUnit",
    "OfferSku",
    "CenterOffer",
    "CenterCandidate",
    "Allocation",
    "AllocationLine",
    "ReserveHedge",
    "UcpCheckout",
    "NormalAllocationResult",
    "EmergencyAllocationResult",
    "UnitLifecycle",
    "CustodyReceipt",
    "Payment",
    "FetFee",
    "Notification",
    "Event",
    "Order",
    # compatibility
    "is_compatible",
    "compatible_donor_types",
    # eligibility
    "check_eligibility",
    "EligibilityResult",
    # ids (Issue 008)
    "IdGenerator",
    "hospital_code",
    "center_code",
    "order_seq",
    "is_canonical_order_id",
    "ORDER_ID_RE",
    "ALLOCATION_ID_RE",
    # allocation
    "allocate_normal",
    "allocate_emergency",
    # reserve
    "reserve",
    "commit",
    "apply_reserve_event",
    "InvalidTransition",
    # custody
    "compute_receipt_hash",
    "dispatch_unit",
    "receive_unit",
    "verify_chain",
    "VerificationResult",
    # payments
    "authorized_amount",
    "final_capture_amount",
    "remainder_to_void",
    "compute_payment",
    "fet_facilitation_fee",
    "courier_transport_fee",
    "PaymentMath",
    # normalization
    "normalize_request",
    "normalize_text_request",
    "normalize_structured_request",
    "NormalizationError",
]
