"""Demonstrate repository writes for the core records.

Creates an order, an allocation, reserves an inventory unit, and records a
payment, custody receipt, donor notification, and an append-only event log entry.

Usage:
    python scripts/repo_smoke.py
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lifelink.domain.custody import dispatch_unit  # noqa: E402
from lifelink.domain.enums import (  # noqa: E402
    AllocationSource,
    AllocationStatus,
    BloodType,
    InventoryState,
    OrderMode,
    PaymentStatus,
    SLATier,
)
from lifelink.domain.models import (  # noqa: E402
    Allocation,
    Event,
    Notification,
    Order,
    Payment,
)
from lifelink.domain.reserve import reserve  # noqa: E402
from lifelink.persistence import build_repositories, get_database  # noqa: E402


def main() -> None:
    db = get_database()
    repos = build_repositories(db)
    now = datetime.now(timezone.utc).isoformat()
    print(f"[smoke] backend = {db.backend}")

    order = Order(
        id="smoke-order-1",
        hospital_id="hosp-1",
        blood_type=BloodType.B_POS,
        units_needed=3,
        deadline=datetime(2026, 6, 22, tzinfo=timezone.utc),
        mode=OrderMode.NORMAL,
    )
    repos.orders.replace(order)
    print(f"[smoke] order        -> {order.id}")

    allocation = Allocation(
        id="smoke-alloc-1",
        order_id=order.id,
        center_id="center-1",
        units=3,
        sla_tier=SLATier.NORMAL,
        source=AllocationSource.FRESH,
        rate=120.0,
        status=AllocationStatus.PROPOSED,
    )
    repos.allocations.replace(allocation)
    print(f"[smoke] allocation   -> {allocation.id}")

    # Reserve an equal tested-stock hedge by transitioning an inventory unit.
    unit = repos.inventory.get("inv-c1-bpos")
    if unit is not None:
        unit.state = reserve(InventoryState.AVAILABLE)
        unit.reserved_for_order_id = order.id
        repos.inventory.replace(unit)
        print(f"[smoke] reserve      -> {unit.id} now {unit.state.value}")

    payment = Payment(
        id="smoke-pay-1",
        order_id=order.id,
        allocation_id=allocation.id,
        authorized_amount=360.0,
        status=PaymentStatus.AUTHORIZED,
    )
    repos.payments.replace(payment)
    print(f"[smoke] payment      -> {payment.id} {payment.status.value}")

    receipt = dispatch_unit("smoke-unit-1", order.id, "center-1", now)
    repos.receipts.insert(receipt)
    print(f"[smoke] receipt      -> {receipt.stage.value} {receipt.hash[:12]}...")

    notification = Notification(
        id="smoke-notif-1",
        donor_id="donor-1",
        type="mocked_calendar",
        payload={"slot": "2026-06-20T10:00:00Z"},
        timestamp=now,
    )
    repos.notifications.replace(notification)
    print(f"[smoke] notification -> {notification.id} {notification.type}")

    event = Event(
        id="smoke-evt-1",
        order_id=order.id,
        event_type="ALLOCATION_PROPOSED",
        actor_id="orchestrator",
        payload={"allocation_id": allocation.id},
        timestamp=now,
    )
    repos.events.insert(event)
    print(f"[smoke] event        -> {event.id} {event.event_type}")

    print(
        "[smoke] counts: "
        f"orders={repos.orders.count()} allocations={repos.allocations.count()} "
        f"payments={repos.payments.count()} receipts={repos.receipts.count()} "
        f"notifications={repos.notifications.count()} events={repos.events.count()}"
    )
    print("[smoke] done")


if __name__ == "__main__":
    main()
