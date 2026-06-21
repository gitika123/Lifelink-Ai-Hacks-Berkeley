"""Custody-gated payment finalization.

Capture is allowed only after each unit's custody chain verifies (both a
``DISPATCHED`` and a ``RECEIVED`` receipt, matched by unit/order). The final
capture pays exactly ``verified_received_units x price_per_unit`` once and the
undelivered remainder is voided/cancelled.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from lifelink.domain.enums import PaymentStatus
from lifelink.domain.models import Event
from lifelink.domain.payments import compute_payment
from lifelink.persistence.repositories import LifeLinkRepositories

from .custody_service import CustodyService
from .payment_gateway import PaymentGateway


@dataclass(frozen=True)
class FinalizeResult:
    payment_intent_id: str
    allocation_units: int
    verified_units: int
    captured: float
    voided: float
    status: str


def finalize_allocation_payment(
    repos: LifeLinkRepositories,
    gateway: PaymentGateway,
    custody: CustodyService,
    *,
    order_id: str,
    allocation_id: str,
    payment_intent_id: str,
    allocation_units: int,
    price_per_unit: float,
    unit_ids: list[str],
    now: datetime,
) -> FinalizeResult:
    """Verify custody per unit, then capture verified units once / void the rest.

    Parameters
    ----------
    unit_ids
        The per-unit IDs for this allocation whose custody chains must verify
        before payment is captured.
    """
    verified = sum(1 for unit_id in unit_ids if custody.verify(unit_id).ok)
    math = compute_payment(allocation_units, verified, price_per_unit)

    if math.captured > 0:
        result = gateway.capture(payment_intent_id, math.captured)
        captured = result.captured_amount
        voided = result.voided_amount
        status = PaymentStatus.CAPTURED if verified >= allocation_units else PaymentStatus.VOIDED
    else:
        result = gateway.cancel(payment_intent_id)
        captured = 0.0
        voided = result.voided_amount
        status = PaymentStatus.CANCELLED

    payment = repos.payments.get(f"pay-{allocation_id}")
    if payment is not None:
        payment.captured_amount = captured
        payment.status = status
        repos.payments.replace(payment)

    repos.events.insert(
        Event(
            id=f"evt-{uuid.uuid4().hex[:8]}",
            order_id=order_id,
            event_type="PAYMENT_FINALIZED",
            actor_id="payment-agent",
            payload={
                "allocation_id": allocation_id,
                "verified_units": verified,
                "allocation_units": allocation_units,
                "captured": captured,
                "voided": voided,
                "status": status.value,
            },
            timestamp=now.isoformat(),
        )
    )
    print(
        f"  [Finalize] alloc={allocation_id} verified={verified}/{allocation_units} "
        f"captured=${captured} voided=${voided} status={status.value}"
    )
    return FinalizeResult(
        payment_intent_id=payment_intent_id,
        allocation_units=allocation_units,
        verified_units=verified,
        captured=captured,
        voided=voided,
        status=status.value,
    )
