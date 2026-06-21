"""Demonstrate Issue 004: payment authorization + custody-gated capture/void.

Runs three scenarios in dry-run (no Stripe credentials needed):

1. Full delivery   -> capture the whole authorized amount.
2. Partial delivery -> capture verified units, void the remainder.
3. No / broken custody -> cancel the hold entirely.

Usage:
    python scripts/demo_payment_custody.py
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lifelink.adapters import (  # noqa: E402
    CustodyService,
    DryRunPaymentGateway,
    finalize_allocation_payment,
)
from lifelink.domain.enums import AllocationSource, PaymentStatus, SLATier  # noqa: E402
from lifelink.domain.models import AllocationLine, Payment  # noqa: E402
from lifelink.orchestrator.payment_hook import authorize_allocation  # noqa: E402
from lifelink.persistence import build_repositories  # noqa: E402
from lifelink.persistence.db import DryRunDatabase  # noqa: E402

NOW = datetime(2026, 6, 19, 12, 0, tzinfo=timezone.utc)
T_DISPATCH = "2026-06-19T08:00:00+00:00"
T_RECEIVE = "2026-06-19T11:00:00+00:00"
PRICE = 120.0


def _scenario(title: str, allocation_units: int, delivered_units: int) -> None:
    print(f"\n=== {title} ===")
    repos = build_repositories(DryRunDatabase())
    gateway = DryRunPaymentGateway()
    custody = CustodyService(repos)

    # Authorize a manual-capture hold for the allocation (Stripe-style).
    line = AllocationLine(
        center_id="center-1",
        units=allocation_units,
        sla_tier=SLATier.NORMAL,
        source=AllocationSource.STOCK,
        price_per_unit=PRICE,
        eta_hours=6.0,
    )
    payment: Payment = authorize_allocation(repos, "order-1", "a1", line, gateway=gateway)

    # Deliver `delivered_units` with full custody; the rest get no receive.
    unit_ids = [f"u{i + 1}" for i in range(allocation_units)]
    for i, unit_id in enumerate(unit_ids):
        custody.dispatch(unit_id, "order-1", "center-1", T_DISPATCH)
        if i < delivered_units:
            custody.receive(unit_id, "order-1", "hospital-1", T_RECEIVE)

    result = finalize_allocation_payment(
        repos,
        gateway,
        custody,
        order_id="order-1",
        allocation_id="a1",
        payment_intent_id=payment.payment_intent_id,
        allocation_units=allocation_units,
        price_per_unit=PRICE,
        unit_ids=unit_ids,
        now=NOW,
    )
    print(
        f"  RESULT: authorized=${payment.authorized_amount} captured=${result.captured} "
        f"voided=${result.voided} status={result.status}"
    )


def main() -> None:
    print("LifeLink Issue 004 — payment + custody adapter demo (dry-run)")
    _scenario("Scenario 1: full delivery (2/2 units)", allocation_units=2, delivered_units=2)
    _scenario("Scenario 2: partial delivery (1/2 units)", allocation_units=2, delivered_units=1)
    _scenario("Scenario 3: no delivery (0/2 units)", allocation_units=2, delivered_units=0)
    print(f"\nDone. (Statuses used: {[s.value for s in PaymentStatus]})")


if __name__ == "__main__":
    main()
