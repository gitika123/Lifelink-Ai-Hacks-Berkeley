"""Payment / Escrow Agent.

Owns authorize / finalize / cancel through messages. Calls the existing
boundary functions in ``orchestrator.payment_hook`` — does NOT reimplement them.

Also records FET facilitation fee placeholders after authorization, using
``fet_facilitation_fee`` from ``lifelink.domain.payments``. This is a RECORDED
placeholder only — no live FET token transfer.

In uAgents mode, this runs as a standalone agent. In direct mode, the
Orchestrator calls the same methods directly.
"""

from __future__ import annotations

import uuid

from lifelink.agent_messages import (
    AuthorizePaymentMessage,
    CancelPaymentMessage,
    FinalizeCaptureMessage,
    PaymentResultMessage,
)
from lifelink.domain.enums import AllocationSource, SLATier
from lifelink.domain.models import AllocationLine, FetFee
from lifelink.domain.payments import fet_facilitation_fee
from lifelink.orchestrator.payment_hook import (
    authorize_allocation,
    cancel_payment,
    finalize_capture,
)
from lifelink.persistence.repositories import LifeLinkRepositories

from .shared import agent_log


class PaymentAgent:
    """Payment / Escrow Agent — owns authorize/finalize/cancel + FET fee recording."""

    def __init__(self, repos: LifeLinkRepositories) -> None:
        self._repos = repos

    @property
    def name(self) -> str:
        return "PaymentAgent"

    def handle_authorize(self, msg: AuthorizePaymentMessage) -> PaymentResultMessage:
        """Authorize a payment for an allocation and record the FET fee."""
        agent_log(self.name, f"Authorizing: allocation={msg.allocation_id} "
                f"{msg.units}u x ${msg.price_per_unit}/u")

        # Build an AllocationLine to match the existing boundary signature.
        line = AllocationLine(
            center_id=msg.center_id,
            units=msg.units,
            sla_tier=SLATier.NORMAL,
            source=AllocationSource(msg.source) if msg.source else AllocationSource.STOCK,
            price_per_unit=msg.price_per_unit,
            eta_hours=0.0,
        )

        payment = authorize_allocation(self._repos, msg.order_id, msg.allocation_id, line)
        agent_log(self.name, f"Authorized ${payment.authorized_amount} "
                f"(status={payment.status.value})")

        # Record FET facilitation fee (dual-rail economy: Stripe + FET).
        order_amount = payment.authorized_amount
        fet_amount = fet_facilitation_fee(order_amount)
        fet_fee = FetFee(
            id=f"fet-{uuid.uuid4().hex[:8]}",
            order_id=msg.order_id,
            center_id=msg.center_id,
            amount_fet=fet_amount,
            tx_hash=None,
            status="recorded",
        )
        self._repos.fet_fees.replace(fet_fee)
        agent_log(self.name, f"FET fee recorded: ${fet_amount} (2% of ${order_amount}) "
                f"— dual-rail placeholder, no live transfer")

        return PaymentResultMessage(
            order_id=msg.order_id,
            allocation_id=msg.allocation_id,
            payment_id=payment.id,
            authorized_amount=payment.authorized_amount,
            status=payment.status.value,
            fet_fee_id=fet_fee.id,
            fet_fee_amount=fet_amount,
        )

    def handle_finalize_capture(self, msg: FinalizeCaptureMessage) -> PaymentResultMessage:
        """Finalize capture for verified received units."""
        agent_log(self.name, f"Finalizing capture: allocation={msg.allocation_id} "
                f"verified_units={msg.verified_received_units}")

        payment = finalize_capture(
            self._repos, msg.order_id, msg.allocation_id, msg.verified_received_units
        )
        agent_log(self.name, f"Captured ${payment.captured_amount} "
                f"(status={payment.status.value})")

        return PaymentResultMessage(
            order_id=msg.order_id,
            allocation_id=msg.allocation_id,
            payment_id=payment.id,
            authorized_amount=payment.authorized_amount,
            status=payment.status.value,
        )

    def handle_cancel(self, msg: CancelPaymentMessage) -> PaymentResultMessage:
        """Cancel/void an authorized payment."""
        agent_log(self.name, f"Cancelling payment: allocation={msg.allocation_id}")

        payment = cancel_payment(self._repos, msg.order_id, msg.allocation_id)
        agent_log(self.name, f"Cancelled (status={payment.status.value})")

        return PaymentResultMessage(
            order_id=msg.order_id,
            allocation_id=msg.allocation_id,
            payment_id=payment.id,
            authorized_amount=payment.authorized_amount,
            status=payment.status.value,
        )
