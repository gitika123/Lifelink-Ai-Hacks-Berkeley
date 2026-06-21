"""Payment hook — authorization, finalize-capture, and cancel stubs.

``authorize_allocation`` creates ``Payment`` records after allocation, donor
acceptance, and reserve confirmation. Pass a ``PaymentGateway`` (Issue 004) to
hold real Stripe funds; omit it for the stub path that runs without credentials.

``finalize_capture`` and ``cancel_payment`` are the agent-layer stubs used by
``PaymentAgent`` in the direct/uAgents flow. The custody-gated real capture is
in ``lifelink.adapters.finalization.finalize_allocation_payment``; these stubs
remain for the agent message path that does not require Stripe credentials.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from lifelink.domain.enums import PaymentStatus
from lifelink.domain.models import AllocationLine, Payment
from lifelink.domain.payments import authorized_amount, final_capture_amount
from lifelink.persistence.repositories import LifeLinkRepositories

if TYPE_CHECKING:
    from lifelink.adapters.payment_gateway import PaymentGateway


def authorize_allocation(
    repos: LifeLinkRepositories,
    order_id: str,
    allocation_id: str,
    line: AllocationLine,
    gateway: PaymentGateway | None = None,
) -> Payment:
    """Authorize a manual-capture PaymentIntent for one center allocation.

    Records the authorized amount (``units x price_per_unit``). When a payment
    ``gateway`` is supplied (Issue 004), it holds the funds and the returned
    PaymentIntent ID is stored on the ``Payment``. With no gateway the hook keeps
    its Issue 003 stub behavior (``payment_intent_id=None``) so the orchestration
    flow still runs without Stripe credentials.
    """
    auth_amount = authorized_amount(line.units, line.price_per_unit)
    payment_intent_id: str | None = None
    if gateway is not None:
        payment_intent_id = gateway.authorize(
            auth_amount,
            "usd",
            idempotency_key=f"{order_id}:{allocation_id}",
            metadata={
                "order_id": order_id,
                "allocation_id": allocation_id,
                "center_id": line.center_id,
            },
        )
    payment = Payment(
        id=f"pay-{allocation_id}",
        order_id=order_id,
        allocation_id=allocation_id,
        authorized_amount=auth_amount,
        captured_amount=0.0,
        payment_intent_id=payment_intent_id,
        status=PaymentStatus.AUTHORIZED,
    )
    repos.payments.replace(payment)
    return payment


def finalize_capture(
    repos: LifeLinkRepositories,
    order_id: str,
    allocation_id: str,
    verified_received_units: int,
) -> Payment:
    """Capture verified received units and void the remainder.

    Stub: reads the existing authorized Payment, computes the capture amount
    (``verified_received_units x price_per_unit``), updates the record to
    CAPTURED, and returns it. Issue 004 will replace this with a real Stripe
    capture + void.
    """
    payment = repos.payments.get(f"pay-{allocation_id}")
    if payment is None:
        raise ValueError(f"No payment found for allocation {allocation_id}")
    price_per_unit = (
        payment.authorized_amount / _allocation_units(repos, allocation_id)
        if _allocation_units(repos, allocation_id) > 0
        else 0.0
    )
    captured = final_capture_amount(verified_received_units, price_per_unit)
    payment.captured_amount = captured
    payment.status = PaymentStatus.CAPTURED
    repos.payments.replace(payment)
    return payment


def cancel_payment(
    repos: LifeLinkRepositories,
    order_id: str,
    allocation_id: str,
) -> Payment:
    """Cancel/void an authorized payment that was never captured.

    Stub: reads the existing authorized Payment, sets status to CANCELLED, and
    returns it. Issue 004 will replace this with a real Stripe void/cancel.
    """
    payment = repos.payments.get(f"pay-{allocation_id}")
    if payment is None:
        raise ValueError(f"No payment found for allocation {allocation_id}")
    payment.status = PaymentStatus.CANCELLED
    repos.payments.replace(payment)
    return payment


def _allocation_units(repos: LifeLinkRepositories, allocation_id: str) -> int:
    """Get the unit count for an allocation (used to derive price_per_unit)."""
    allocation = repos.allocations.get(allocation_id)
    if allocation is not None:
        return allocation.units
    return 0
