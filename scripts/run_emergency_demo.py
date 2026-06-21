"""Run the Emergency Quick SLA (QSLA) demo from seeded data.

This script demonstrates the full Issue 006 emergency orchestration flow:

1. Reset and seed deterministic demo data.
2. Run ``run_emergency_order`` with the Emergency O- whole-blood SHORTAGE
   scenario (hospital has 1 O- on hand, requests 5u -> balance 4u; only 3u of
   pre-tested O- stock available across centers -> partial fulfillment + 1u
   escalated).
3. Run ``handle_emergency_dispatch`` for custody dispatch/receive + payment
   final capture on the delivered units.
4. Print normalized request, Quick SLA candidate offers, fastest-first
   allocation, partial fulfillment, escalation, custody receipts, and payment
   finalization.

Emergency rules enforced by the flow:
- Pre-tested stock ONLY (no fresh donation, no donor agents, no reserve hedge).
- Fastest-first by Quick SLA ETA; price is ignored.
- Partial fulfillment: dispatch whatever is available immediately.
- Unfilled units are explicitly escalated.
- Delivered units require dispatch + receive custody receipts before capture.

Usage:
    python scripts/run_emergency_demo.py
    python scripts/run_emergency_demo.py --text "EMERGENCY need 5 units O- within 30 minutes"
    python scripts/run_emergency_demo.py --no-reset
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Ensure Unicode output (arrows, em-dashes) works on the default Windows
# console (cp1252) without raising UnicodeEncodeError.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):  # pragma: no cover - stream without reconfigure
    pass

from lifelink.adapters.payment_gateway import get_payment_gateway  # noqa: E402
from lifelink.fixtures import DEMO_NOW, seed_dataset  # noqa: E402
from lifelink.orchestrator import (  # noqa: E402
    handle_emergency_dispatch,
    run_emergency_order,
)
from lifelink.persistence import build_repositories, get_database  # noqa: E402
from lifelink.runtime import load_env  # noqa: E402

SEPARATOR = "=" * 72


def main() -> None:
    load_env()  # pick up real credentials from .env at runtime (Stripe, Mongo, etc.)
    parser = argparse.ArgumentParser(description="Run the LifeLink Emergency QSLA demo")
    parser.add_argument(
        "--text",
        default=None,
        help="Free-text emergency blood request (default: structured O- 5u 30min)",
    )
    parser.add_argument(
        "--no-reset",
        action="store_true",
        help="Do not clear existing data before seeding",
    )
    args = parser.parse_args()

    db = get_database()
    gateway = get_payment_gateway()
    print(f"\n{SEPARATOR}")
    print("LifeLink — Emergency Quick SLA (QSLA) Demo")
    print(SEPARATOR)
    print(f"Backend: {db.backend}")
    print(f"Payment gateway: {gateway.backend}")

    if not args.no_reset:
        db.reset()
        print("[seed] Cleared existing data")

    repos = build_repositories(db)
    dataset = seed_dataset(repos)
    print(f"[seed] {len(dataset.centers)} centers, {len(dataset.donors)} donors, "
        f"{len(dataset.inventory)} inventory records\n")

    # -- Phase 1: Emergency allocation -------------------------------------- #
    print(f"{SEPARATOR}")
    print("Phase 1: Emergency Request → Quick SLA Offers → Fastest-First Allocation")
    print("         → Partial Fulfillment → Escalation → Payment Authorization")
    print(SEPARATOR)

    if args.text:
        result = run_emergency_order(
            repos, args.text, DEMO_NOW, hospital_id="hosp-1",
            gateway=gateway,
        )
    else:
        structured = {
            "hospital_id": "hosp-1",
            "blood_type": "O-",
            "component": "whole",
            "units_needed": 5,
            "deadline_minutes": 30,
            "mode": "emergency",
        }
        result = run_emergency_order(
            repos, structured, DEMO_NOW, gateway=gateway
        )

    print(f"\n{SEPARATOR}")
    print("Phase 1 Results — Normalized Request & Allocation")
    print(SEPARATOR)
    print(f"  Order ID:          {result.order.id}")
    print(f"  Mode:              {result.request.mode.value}")
    print(f"  Blood type:        {result.request.blood_type.value}")
    print(f"  Units needed:      {result.request.units_needed}")
    print(f"  Hospital stock:    {result.hospital_stock}")
    print(f"  External balance:  {result.balance}")
    print(f"  Units filled:      {result.units_filled}")
    print(f"  Units escalated:   {result.units_escalated}")
    print(f"  Order status:      {result.order.status.value}")
    print()

    print("  Quick SLA candidate offers (price ignored for emergency):")
    for c in result.candidates:
        print(f"    {c.center_id}: quick_stock={c.quick_units_available} "
            f"eta={c.quick_eta_minutes}min price=${c.quick_price_per_unit}/u (ignored)")
    print()

    print("  Fastest-first allocation (pre-tested stock only):")
    for line in result.allocation_lines:
        print(f"    center={line.center_id} units={line.units} "
            f"sla={line.sla_tier.value} source={line.source.value} "
            f"eta={int(line.eta_hours * 60)}min price=${line.price_per_unit}/u")
    print()

    if result.units_escalated > 0:
        print(f"  PARTIAL FULFILLMENT: {result.units_filled}u dispatched now, "
            f"{result.units_escalated}u UNFILLED — SHORTAGE ESCALATED.")
        print("  Escalation: regional blood network + hospital blood bank "
            "administrator notified (same-day fresh donation cannot close gap).")
    else:
        print("  Emergency order fully allocated from pre-tested stock.")
    print()

    print("  Payment authorizations:")
    for p in result.payments:
        print(f"    {p.id}: authorized=${p.authorized_amount} status={p.status.value} "
            f"intent={p.payment_intent_id}")
    print()

    lifecycles = repos.units_lifecycle.list({"order_id": result.order.id})
    print(f"  Unit lifecycles: {len(lifecycles)} (pre-tested stock -> COMMITTED, no testing dwell)")
    for lc in lifecycles:
        print(f"    {lc.id}: state={lc.state.value} alloc={lc.allocation_id}")
    print()

    event_count = repos.events.count({"order_id": result.order.id})
    print(f"  Events logged: {event_count}")
    print(f"  Next required event: {result.next_event}")

    # -- Phase 2: Custody dispatch/receive + payment capture --------------- #
    if result.next_event == "DISPATCH":
        print(f"\n{SEPARATOR}")
        print("Phase 2: Custody Dispatch/Receive → Chain Verification → Payment Capture")
        print(SEPARATOR)

        dispatch_result = handle_emergency_dispatch(
            repos, result.order.id, DEMO_NOW, hospital_id="hosp-1", gateway=gateway
        )

        print(f"\n{SEPARATOR}")
        print("Phase 2 Results — Custody Receipts & Payment Finalization")
        print(SEPARATOR)
        print(f"  Units dispatched: {len(dispatch_result.dispatch_receipts)}")
        print(f"  Units received:   {len(dispatch_result.receive_receipts)}")
        print(f"  Units verified:   {len(dispatch_result.verified_unit_ids)}")
        print()

        print("  Custody receipts (hash-chained dispatch → receive):")
        receipts = zip(
            dispatch_result.dispatch_receipts,
            dispatch_result.receive_receipts,
            strict=False,
        )
        for d, r in receipts:
            print(f"    unit={d.unit_id}")
            print(f"      dispatch: signer={d.signer_id} hash={d.hash[:16]}...")
            print(f"      receive:  signer={r.signer_id} hash={r.hash[:16]}... "
                f"chained-to={r.previous_hash[:16]}...")
        print()

        print("  Payment finalization (capture only verified received units):")
        for p in dispatch_result.captured_payments:
            print(f"    {p.id}: captured=${p.captured_amount} "
                f"authorized=${p.authorized_amount} status={p.status.value}")
        for p in dispatch_result.cancelled_payments:
            print(f"    {p.id}: CANCELLED (no received units) status={p.status.value}")
        print()

        allocations = repos.allocations.list({"order_id": result.order.id})
        print("  Allocation final status:")
        for a in allocations:
            print(f"    {a.id}: center={a.center_id} units={a.units} status={a.status.value}")
        print()

        total_events = repos.events.count({"order_id": result.order.id})
        print(f"  Total events: {total_events}")

    print(f"\n{SEPARATOR}")
    print("Emergency QSLA demo complete.")
    print("Key behaviors shown: pre-tested stock only, fastest-first allocation,")
    print("partial fulfillment, escalation, custody receipts, payment finalization.")
    print(SEPARATOR)


if __name__ == "__main__":
    main()
