"""Payment amount calculation helpers (Stripe manual-capture model).

One manual-capture PaymentIntent per center allocation:

* authorize ``allocation_units x price_per_unit``,
* capture exactly ``verified_received_units x price_per_unit`` once,
* void/cancel the undelivered remainder.

These are pure money-math helpers; the actual Stripe calls live in Issue 004.
"""

from __future__ import annotations

from dataclasses import dataclass

from .constants import (
    BROADCAST_BASE_FEE_FET,
    BROADCAST_PER_CENTER_FEE_FET,
    COURIER_BASE_FEE_FET,
    COURIER_PER_UNIT_FEE_FET,
    FET_FACILITATION_FEE_RATE,
    LAB_BASE_FEE_FET,
    LAB_PER_UNIT_FEE_FET,
)


def authorized_amount(allocation_units: int, price_per_unit: float) -> float:
    """Amount to hold when authorizing a center allocation's PaymentIntent."""
    if allocation_units < 0:
        raise ValueError("allocation_units must be >= 0")
    if price_per_unit < 0:
        raise ValueError("price_per_unit must be >= 0")
    return round(allocation_units * price_per_unit, 2)


def final_capture_amount(verified_received_units: int, price_per_unit: float) -> float:
    """Amount to capture once: only verified received units are paid for."""
    if verified_received_units < 0:
        raise ValueError("verified_received_units must be >= 0")
    if price_per_unit < 0:
        raise ValueError("price_per_unit must be >= 0")
    return round(verified_received_units * price_per_unit, 2)


def remainder_to_void(authorized: float, captured: float) -> float:
    """Undelivered remainder to void/cancel after final capture."""
    return round(max(authorized - captured, 0.0), 2)


@dataclass(frozen=True)
class PaymentMath:
    authorized: float
    captured: float
    voided: float


def compute_payment(
    allocation_units: int,
    verified_received_units: int,
    price_per_unit: float,
) -> PaymentMath:
    """Compute authorize / capture / void amounts for one center allocation.

    ``verified_received_units`` is clamped to ``allocation_units`` — a center can
    never be paid for more units than were allocated.
    """
    if verified_received_units > allocation_units:
        verified_received_units = allocation_units
    authorized = authorized_amount(allocation_units, price_per_unit)
    captured = final_capture_amount(verified_received_units, price_per_unit)
    return PaymentMath(
        authorized=authorized,
        captured=captured,
        voided=remainder_to_void(authorized, captured),
    )


def fet_facilitation_fee(order_amount: float, rate: float = FET_FACILITATION_FEE_RATE) -> float:
    """Agent-native marketplace facilitation fee placeholder (FET rail)."""
    if order_amount < 0:
        raise ValueError("order_amount must be >= 0")
    return round(order_amount * rate, 2)


def courier_transport_fee(
    units: int,
    base_fee_fet: float = COURIER_BASE_FEE_FET,
    per_unit_fee_fet: float = COURIER_PER_UNIT_FEE_FET,
) -> float:
    """FET amount paid to the Courier agent for transporting ``units`` allocated
    blood units (Issue 012).

    This is a LOGISTICS service fee — NOT a donor payment. Blood donation stays
    free and voluntary; FET only pays the cold-chain courier. The fee is a small
    fixed base plus a per-unit amount so a funded testnet wallet can sustain many
    demo runs while still producing a non-trivial on-chain transfer.

    ``units`` is clamped to >= 0; a zero-unit transport (no dispatch) returns the
    base fee only when ``base_fee_fet > 0`` and the caller explicitly requests a
    quote — but the orchestrator path skips quoting when no units are dispatched.
    """
    if units < 0:
        raise ValueError("units must be >= 0")
    if base_fee_fet < 0:
        raise ValueError("base_fee_fet must be >= 0")
    if per_unit_fee_fet < 0:
        raise ValueError("per_unit_fee_fet must be >= 0")
    return round(base_fee_fet + units * per_unit_fee_fet, 6)


def lab_testing_fee(
    units: int,
    base_fee_fet: float = LAB_BASE_FEE_FET,
    per_unit_fee_fet: float = LAB_PER_UNIT_FEE_FET,
) -> float:
    """FET amount paid to the Lab agent for expedited testing of ``units`` fresh
    donation units (Issue 021).

    This is a LABORATORY service fee — NOT a donor payment. Blood donation stays
    free and voluntary; FET only pays the lab for the expedited testing /
    cross-match service. Small fixed base plus a per-unit amount.
    """
    if units < 0:
        raise ValueError("units must be >= 0")
    if base_fee_fet < 0:
        raise ValueError("base_fee_fet must be >= 0")
    if per_unit_fee_fet < 0:
        raise ValueError("per_unit_fee_fet must be >= 0")
    return round(base_fee_fet + units * per_unit_fee_fet, 6)


def broadcast_fee(
    center_count: int,
    base_fee_fet: float = BROADCAST_BASE_FEE_FET,
    per_center_fee_fet: float = BROADCAST_PER_CENTER_FEE_FET,
) -> float:
    """FET amount paid to the Broadcast agent to fan out an emergency RFQ to
    ``center_count`` centers (Issue 021).

    This is a NETWORK COORDINATION service fee — NOT a donor payment. Blood
    donation stays free and voluntary; FET only pays the broadcast service for
    fanning out the emergency request. Small fixed base plus a per-center amount.
    """
    if center_count < 0:
        raise ValueError("center_count must be >= 0")
    if base_fee_fet < 0:
        raise ValueError("base_fee_fet must be >= 0")
    if per_center_fee_fet < 0:
        raise ValueError("per_center_fee_fet must be >= 0")
    return round(base_fee_fet + center_count * per_center_fee_fet, 6)
