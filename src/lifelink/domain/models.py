"""Pure domain schemas for LifeLink.

These are plain ``dataclasses`` (standard library only) so the domain layer stays
free of uAgents / pydantic / MongoDB coupling. Later issues can map these to
uAgents ``Model`` message types or MongoDB documents, but the rules in this
package operate on these structures directly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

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
    SLATier,
    UnitLifecycleState,
)

# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class BloodRequest:
    """Normalized hospital blood request (output of request normalization)."""

    hospital_id: str
    blood_type: BloodType
    component: Component
    units_needed: int
    deadline: datetime
    mode: OrderMode

    def slack_hours(self, now: datetime) -> float:
        """Hours of slack between ``now`` and the deadline (can be negative)."""
        return (self.deadline - now).total_seconds() / 3600.0


# --------------------------------------------------------------------------- #
# Actors
# --------------------------------------------------------------------------- #


@dataclass
class Hospital:
    id: str
    name: str
    location: str
    par_levels: dict[str, int] = field(default_factory=dict)
    stock: dict[str, int] = field(default_factory=dict)
    # Issue 017 — Geo/Maps MCP live distance/ETA. Optional coordinates
    # (``location {lat,lng}`` per the Issue 002 data-model extension) so the
    # Geo/Maps MCP can compute real distance/ETA to centers. ``None`` keeps the
    # record backward-compatible with pre-017 seed data and tests.
    lat: float | None = None
    lng: float | None = None


@dataclass
class Center:
    id: str
    name: str
    location: str
    donor_ids: list[str] = field(default_factory=list)
    merchant_config: dict = field(default_factory=dict)
    sla_config: dict = field(default_factory=dict)
    # Issue 017 — Geo/Maps MCP live distance/ETA. Optional coordinates
    # (``location {lat,lng}`` per the Issue 002 data-model extension) so the
    # Geo/Maps MCP can compute real distance/ETA to the requesting hospital and
    # to donors. ``None`` keeps the record backward-compatible with pre-017
    # seed data and tests.
    lat: float | None = None
    lng: float | None = None


@dataclass
class Donor:
    id: str
    blood_type: BloodType
    last_donation: datetime | None = None
    deferrals: list[str] = field(default_factory=list)
    available: bool = True
    max_distance_miles: float = 10.0
    emergency_optin: bool = False
    auto_accept: bool = True


# --------------------------------------------------------------------------- #
# Inventory
# --------------------------------------------------------------------------- #


@dataclass
class InventoryUnit:
    id: str
    owner_type: str  # "hospital" | "center"
    owner_id: str
    blood_type: BloodType
    units: int
    state: InventoryState = InventoryState.AVAILABLE
    component: Component = Component.WHOLE
    tested: bool = True
    reserved_for_order_id: str | None = None
    expiry: datetime | None = None


# --------------------------------------------------------------------------- #
# UCP offers / catalog
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class OfferSku:
    """A single UCP SKU: one ``(blood_type x SLA-tier)`` line for a center."""

    sku: str
    blood_type: BloodType
    sla_tier: SLATier
    units_available: int
    price_per_unit: float
    eta_minutes: int
    tested: bool = True


@dataclass
class CenterOffer:
    order_id: str
    center_id: str
    skus: list[OfferSku] = field(default_factory=list)
    can_use_donors: bool = False


@dataclass(frozen=True)
class CenterCandidate:
    """Flattened per-center view consumed by the allocation algorithm.

    Combines a center's normal-tier and quick-tier offer for one blood type with
    its fresh-donation capability, so allocation does not need to re-parse SKUs.
    """

    center_id: str
    # Normal SLA (cheaper / slower) — tested stock.
    normal_price_per_unit: float
    normal_eta_hours: float
    normal_units_available: int
    # Quick SLA (pricier / faster) — pre-tested stock only.
    quick_price_per_unit: float = 0.0
    quick_eta_minutes: int = 0
    quick_units_available: int = 0
    # Fresh-donation capability for normal multi-day testable horizons.
    has_eligible_donor: bool = False
    fresh_price_per_unit: float | None = None

    def fresh_price(self) -> float:
        if self.fresh_price_per_unit is None:
            return self.normal_price_per_unit
        return self.fresh_price_per_unit


# --------------------------------------------------------------------------- #
# Allocation results
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class AllocationLine:
    center_id: str
    units: int
    sla_tier: SLATier
    source: AllocationSource
    price_per_unit: float
    eta_hours: float
    status: AllocationStatus = AllocationStatus.PROPOSED

    def amount(self) -> float:
        return self.units * self.price_per_unit


@dataclass(frozen=True)
class ReserveHedge:
    """Equal tested-stock reserve held as a fallback for a fresh-donation line."""

    center_id: str
    units: int
    for_order_id: str | None = None


@dataclass(frozen=True)
class NormalAllocationResult:
    lines: list[AllocationLine]
    reserves: list[ReserveHedge]
    units_filled: int
    units_unfilled: int

    @property
    def fully_filled(self) -> bool:
        return self.units_unfilled == 0


@dataclass(frozen=True)
class EmergencyAllocationResult:
    lines: list[AllocationLine]
    units_filled: int
    units_escalated: int

    @property
    def fully_filled(self) -> bool:
        return self.units_escalated == 0

    @property
    def is_partial(self) -> bool:
        return self.units_filled > 0 and self.units_escalated > 0


# --------------------------------------------------------------------------- #
# Lifecycle / custody / payment / events
# --------------------------------------------------------------------------- #


@dataclass
class UnitLifecycle:
    id: str
    order_id: str
    allocation_id: str
    state: UnitLifecycleState = UnitLifecycleState.DONOR_INVITED
    donor_id: str | None = None
    timestamps: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CustodyReceipt:
    unit_id: str
    order_id: str
    stage: ReceiptStage
    signer_id: str
    timestamp: str
    previous_hash: str | None
    hash: str
    aevs_reference_id: str | None = None


@dataclass
class Payment:
    id: str
    order_id: str
    allocation_id: str
    authorized_amount: float
    captured_amount: float = 0.0
    payment_intent_id: str | None = None
    status: PaymentStatus = PaymentStatus.AUTHORIZED


@dataclass
class FetFee:
    id: str
    order_id: str
    center_id: str
    amount_fet: float
    tx_hash: str | None = None
    status: str = "recorded"


@dataclass
class Notification:
    id: str
    donor_id: str
    type: str  # "mocked_calendar" | "mocked_notification"
    payload: dict = field(default_factory=dict)
    timestamp: str | None = None


@dataclass
class Event:
    id: str
    order_id: str
    event_type: str
    actor_id: str
    payload: dict = field(default_factory=dict)
    timestamp: str | None = None


@dataclass
class Order:
    id: str
    hospital_id: str
    blood_type: BloodType
    units_needed: int
    deadline: datetime
    mode: OrderMode
    component: Component = Component.WHOLE
    status: OrderStatus = OrderStatus.CREATED
    # Optional idempotency key (Issue 010). When set, a retried request carrying
    # the same key replays the existing order instead of creating a duplicate
    # (and re-authorizing a duplicate payment).
    idempotency_key: str | None = None


@dataclass
class Allocation:
    """Persisted center allocation record (one per center per order)."""

    id: str
    order_id: str
    center_id: str
    units: int
    sla_tier: SLATier
    source: AllocationSource
    rate: float
    status: AllocationStatus = AllocationStatus.PROPOSED


@dataclass
class UcpCheckout:
    """Persisted UCP checkout: the request sent and the receipt returned."""

    id: str
    order_id: str
    center_id: str
    checkout_request: dict = field(default_factory=dict)
    checkout_receipt: dict = field(default_factory=dict)
    status: str = "pending"
