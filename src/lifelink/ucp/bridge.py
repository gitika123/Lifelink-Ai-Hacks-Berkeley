"""UCP -> LifeLink bridge (Issue 025).

A completed UCP checkout creates a **real LifeLink order** by driving the
existing orchestrator flow (:func:`lifelink.orchestrator.flow.run_normal_order`)
— the SAME flow the ASI:One chat path uses — so a UCP checkout produces the
SAME ``Order`` / ``Allocation`` / ``Event`` records and shows up in the Issue
013 event stream. The bridge does NOT fork a parallel fake flow.

On completion the bridge:

1. Maps the checkout line items to a structured ``BloodRequest`` dict and calls
   ``run_normal_order`` (real allocation, inventory claim, events).
2. Settles the FET total via :class:`lifelink.ucp.payment.FetPaymentHandler`
   (real on-chain FET when ``FET_MNEMONIC`` is set; labeled-simulated
   otherwise — never a fake tx hash).
3. Persists a :class:`lifelink.domain.models.FetFee` record (mirroring Issue
   012) and emits an ``FET_FEE_PAID`` event with the tx hash in its payload.
4. Marks the checkout ``completed`` with the order confirmation + tx hash, and
   builds the spec-shaped UCP :class:`~lifelink.ucp.models.Order`.

The orchestrator flow is the state authority; the bridge only feeds it a
request and records the settlement on top. Killing the UCP server never
affects the agent path (the bridge runs only inside a checkout completion).
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from lifelink.domain.models import Event, FetFee
from lifelink.domain.models import Order as LifeLinkOrder
from lifelink.orchestrator.flow import NormalOrderResult, run_normal_order
from lifelink.persistence.repositories import LifeLinkRepositories

from .checkout import CheckoutStore
from .models import (
    FET_CURRENCY,
    LineItem,
    Order,
    OrderConfirmation,
    Total,
    fet_to_minor,
)
from .payment import FetPaymentHandler, SettlementResult

#: Default deadline horizon (hours) for a UCP-procured Normal order. UCP
#: checkouts are B2B procurements of tested stock, so a multi-day Normal SLA
#: horizon is appropriate. Override with ``LIFELINK_UCP_DEADLINE_HOURS``.
DEFAULT_DEADLINE_HOURS = 72

#: Actor id stamped on UCP settlement events (surfaces in the event stream).
UCP_ACTOR_ID = "ucp-merchant"


@dataclass
class BridgeResult:
    """Outcome of completing a UCP checkout through the LifeLink flow."""

    checkout_id: str
    lifelink_order: LifeLinkOrder
    ucp_order: Order
    settlement: SettlementResult
    events: list[Event] = field(default_factory=list)
    allocation_result: NormalOrderResult | None = None

    @property
    def order_id(self) -> str:
        return self.lifelink_order.id

    @property
    def tx_hash(self) -> str:
        return self.settlement.tx_hash


class UcpBridge:
    """Drives a UCP checkout completion through the real LifeLink orchestrator."""

    def __init__(
        self,
        repos: LifeLinkRepositories,
        store: CheckoutStore,
        payment_handler: FetPaymentHandler,
        *,
        base_url: str = "http://127.0.0.1:8090",
        default_hospital_id: str = "hosp-1",
    ) -> None:
        self._repos = repos
        self._store = store
        self._pay = payment_handler
        self._base_url = base_url.rstrip("/")
        self._default_hospital_id = (
            os.environ.get("LIFELINK_UCP_HOSPITAL_ID", "") or default_hospital_id
        )

    def complete(self, session_id: str, now: datetime | None = None) -> BridgeResult:
        """Complete a checkout: create the LifeLink order, settle FET, record events."""
        now = now or datetime.now(timezone.utc)
        session = self._store.get(session_id)

        # 1) Reserve the session against a concurrent duplicate complete.
        self._store.mark_complete_in_progress(session_id)

        # 2) Map line items -> structured BloodRequest + run the real flow.
        units_needed = sum(li.quantity for li in session.line_items)
        hospital_id = session.hospital_id or self._default_hospital_id
        request = {
            "hospital_id": hospital_id,
            "blood_type": session.blood_type,
            "units_needed": units_needed,
            "component": "whole",
            "mode": "normal",
            "deadline_hours": _deadline_hours(),
        }
        idempotency_key = f"ucp:{session_id}"
        result = run_normal_order(
            self._repos,
            request,
            now,
            hospital_id=hospital_id,
            idempotency_key=idempotency_key,
        )
        order = result.order
        events: list[Event] = list(result.events)

        # 3) Settle the FET total via the shared ledger.
        settlement = self._pay.settle(
            amount_fet=session.fet_total,
            order_id=order.id,
            center_id=session.center_id or "",
        )

        # 4) Persist the FetFee receipt (mirrors Issue 012 courier payment).
        fet_fee = FetFee(
            id=f"fet-ucp-{uuid.uuid4().hex[:8]}",
            order_id=order.id,
            center_id=session.center_id or "",
            amount_fet=settlement.amount_fet,
            tx_hash=settlement.tx_hash,
            status=settlement.status,
        )
        self._repos.fet_fees.replace(fet_fee)

        # 5) Emit FET_FEE_PAID so the event stream / dashboard surface the
        #    UCP settlement (same event type + payload shape as Issue 012).
        fet_event = Event(
            id=f"evt-{uuid.uuid4().hex[:10]}",
            order_id=order.id,
            event_type="FET_FEE_PAID",
            actor_id=UCP_ACTOR_ID,
            payload={
                "courier_id": session.center_id,  # payee reference (center merchant)
                "center_id": session.center_id,
                "amount_fet": settlement.amount_fet,
                "tx_hash": settlement.tx_hash,
                "units": units_needed,
                "status": settlement.status,
                "simulated": settlement.is_simulated,
                "source": "ucp-checkout",
                "checkout_id": session_id,
            },
            timestamp=now.isoformat(),
        )
        self._repos.events.insert(fet_event)
        events.append(fet_event)

        # 6) Build the spec-shaped UCP order + confirmation, mark completed.
        permalink = f"{self._base_url}/ucp/orders/{order.id}"
        confirmation = OrderConfirmation(
            id=order.id, permalink_url=permalink, label=f"LifeLink {order.id}"
        )
        ucp_order = _build_ucp_order(session.line_items, order.id, permalink)
        self._store.mark_completed(session_id, confirmation, settlement.tx_hash, order.id)

        return BridgeResult(
            checkout_id=session_id,
            lifelink_order=order,
            ucp_order=ucp_order,
            settlement=settlement,
            events=events,
            allocation_result=result,
        )

    def get_order(self, order_id: str) -> Order | None:
        """Build the spec-shaped UCP order for a persisted LifeLink order id."""
        ll = self._repos.orders.get(order_id)
        if ll is None:
            return None
        permalink = f"{self._base_url}/ucp/orders/{order_id}"
        # Reconstruct line items from the LifeLink allocations for this order.
        # When the order was fulfilled entirely from hospital on-hand stock
        # (no external allocations), fall back to a single line covering the
        # order's units_needed so the UCP order still has line_items.
        allocations = self._repos.allocations.list({"order_id": order_id})
        lines: list[LineItem] = []
        price_minor = fet_to_minor(_unit_fet_price())
        for alloc in allocations:
            sku = f"{alloc.center_id}-normal-{ll.blood_type.value}"
            item = _item(sku, ll.blood_type.value, alloc.center_id, price_minor)
            lines.append(LineItem(
                id=f"li_{alloc.id}",
                item=item,
                quantity=alloc.units,
                totals=[
                    Total(type="subtotal", amount=alloc.units * price_minor),
                    Total(type="total", amount=alloc.units * price_minor),
                ],
            ))
        if not lines:
            sku = f"hospital-{ll.hospital_id}-normal-{ll.blood_type.value}"
            item = _item(sku, ll.blood_type.value, ll.hospital_id, price_minor)
            lines.append(LineItem(
                id=f"li_{order_id}",
                item=item,
                quantity=ll.units_needed,
                totals=[
                    Total(type="subtotal", amount=ll.units_needed * price_minor),
                    Total(type="total", amount=ll.units_needed * price_minor),
                ],
            ))
        return _build_ucp_order(lines, order_id, permalink, currency=FET_CURRENCY)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _deadline_hours() -> float:
    raw = os.environ.get("LIFELINK_UCP_DEADLINE_HOURS")
    if raw is None:
        return float(DEFAULT_DEADLINE_HOURS)
    try:
        return float(raw)
    except ValueError:
        return float(DEFAULT_DEADLINE_HOURS)


def _unit_fet_price() -> float:
    raw = os.environ.get("LIFELINK_UCP_FET_PRICE_PER_UNIT")
    if raw is None:
        return 1.0
    try:
        return float(raw)
    except ValueError:
        return 1.0


def _item(sku: str, blood_type: str, center_id: str, price_minor: int):
    from .models import Item
    return Item(
        id=sku,
        title=f"{blood_type} tested whole blood (Normal SLA) — {center_id}",
        price=price_minor,
    )


def _build_ucp_order(
    lines: list[LineItem],
    order_id: str,
    permalink_url: str,
    *,
    currency: str = FET_CURRENCY,
) -> Order:
    subtotal = sum(li.subtotal_minor for li in lines)
    return Order(
        id=order_id,
        checkout_id="",
        permalink_url=permalink_url,
        line_items=lines,
        currency=currency,
        totals=[
            Total(type="subtotal", amount=subtotal, display_text="Subtotal"),
            Total(type="total", amount=subtotal, display_text="Total"),
        ],
        fulfillment={
            "expectations": [
                {
                    "id": f"exp_{order_id}",
                    "line_items": [{"id": li.id, "quantity": li.quantity} for li in lines],
                    "method_type": "pickup",
                    "description": "Allocated tested blood units — custody dispatch pending",
                    "fulfillable_on": "now",
                }
            ],
            "events": [],
        },
        label=f"LifeLink {order_id}",
    )


__all__ = [
    "DEFAULT_DEADLINE_HOURS",
    "BridgeResult",
    "UcpBridge",
    "UCP_ACTOR_ID",
]
