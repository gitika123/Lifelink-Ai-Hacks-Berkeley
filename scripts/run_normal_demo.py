"""Run the Normal SLA fresh-donation demo from seeded data.

This script demonstrates the full Issue 003 orchestration flow:

1. Reset and seed deterministic demo data.
2. Run ``run_normal_order`` with the guaranteed B+ success scenario.
3. Emit ``LAB_RESULT_RECEIVED`` to advance testing dwell.
4. Print normalized request, hospital stock balance, center offers, chosen
   allocation, donor decisions, reserve state, payment authorization reference,
   and next required event at each stage.

Usage:
    python scripts/run_normal_demo.py
    python scripts/run_normal_demo.py --text "Need 5 units B+ whole blood within 72 hours"
    python scripts/run_normal_demo.py --no-reset
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Ensure Unicode output (arrows, em-dashes) works on the default Windows
# console (cp1252) without raising UnicodeEncodeError.
try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):  # pragma: no cover - stream without reconfigure
    pass

from agents.orchestrator_agent import OrchestratorAgent  # noqa: E402

from lifelink.adapters.payment_gateway import get_payment_gateway  # noqa: E402
from lifelink.fixtures import DEMO_NOW, seed_dataset  # noqa: E402
from lifelink.orchestrator import handle_lab_result, run_normal_order  # noqa: E402
from lifelink.persistence import build_repositories, get_database  # noqa: E402
from lifelink.runtime import load_env  # noqa: E402

SEPARATOR = "=" * 72


def main() -> None:
    load_env()  # pick up real credentials from .env at runtime (Stripe, Mongo, etc.)
    parser = argparse.ArgumentParser(description="Run the LifeLink Normal SLA demo")
    parser.add_argument(
        "--text",
        default=None,
        help="Free-text blood request (default: structured B+ 5u 72h)",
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
    print("LifeLink — Normal SLA Fresh-Donation Demo")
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

    # -- Run the Normal order flow ------------------------------------------- #
    print(f"{SEPARATOR}")
    print("Phase 1: Request → Allocation → Donor → Reserve → Payment")
    print(SEPARATOR)

    if args.text:
        result = run_normal_order(
            repos, args.text, DEMO_NOW, hospital_id="hosp-1",
            gateway=gateway,
        )
    else:
        structured = {
            "hospital_id": "hosp-1",
            "blood_type": "B+",
            "component": "whole",
            "units_needed": 5,
            "deadline_hours": 72,
            "mode": "normal",
        }
        result = run_normal_order(
            repos, structured, DEMO_NOW, gateway=gateway
        )

    print(f"\n{SEPARATOR}")
    print("Phase 1 Results")
    print(SEPARATOR)
    print(f"  Order ID:          {result.order.id}")
    print(f"  Blood type:        {result.request.blood_type.value}")
    print(f"  Units needed:      {result.request.units_needed}")
    print(f"  Hospital stock:    {result.hospital_stock}")
    print(f"  External balance:  {result.balance}")
    filled = sum(ln.units for ln in result.allocation_lines)
    print(f"  Units filled:      {filled}")
    print(f"  Units unfilled:    {max(result.balance - filled, 0)}")
    print()

    for line in result.allocation_lines:
        print(f"  Allocation: center={line.center_id} "
            f"units={line.units} "
            f"source={line.source.value} "
            f"sla={line.sla_tier.value} "
            f"price={line.price_per_unit}/u "
            f"eta={line.eta_hours}h")

    print()
    for dd in result.donor_decisions:
        status = "ACCEPTED" if dd.auto_accepted else "REJECTED"
        reasons = f" ({', '.join(dd.reasons)})" if dd.reasons else ""
        print(f"  Donor {dd.donor_id} @ {dd.center_id}: {status}{reasons}")

    print()
    print(f"  Reserve hedges: {len(result.reserves)}")
    for rh in result.reserves:
        print(f"    center={rh.center_id} units={rh.units}")

    print()
    for p in result.payments:
        print(f"  Payment: id={p.id} "
            f"amount=${p.authorized_amount} "
            f"status={p.status.value} "
            f"intent={p.payment_intent_id}")

    print()
    reserved = repos.inventory.list({"reserved_for_order_id": result.order.id})
    print(f"  Reserved inventory units: {len(reserved)}")
    for inv in reserved:
        print(f"    {inv.id}: {inv.blood_type.value} {inv.units}u state={inv.state.value}")

    print()
    lifecycles = repos.units_lifecycle.list({"order_id": result.order.id})
    print(f"  Unit lifecycles: {len(lifecycles)}")
    for lc in lifecycles:
        print(f"    {lc.id}: state={lc.state.value} "
            f"donor={lc.donor_id} alloc={lc.allocation_id}")

    print()
    event_count = repos.events.count({"order_id": result.order.id})
    print(f"  Events logged: {event_count}")
    print(f"  Next required event: {result.next_event}")

    # -- Emit LAB_RESULT_RECEIVED ------------------------------------------- #
    if result.next_event == "LAB_RESULT_RECEIVED":
        print(f"\n{SEPARATOR}")
        print("Phase 2: LAB_RESULT_RECEIVED → Release Reserve → Ready for Dispatch")
        print(SEPARATOR)

        lab_result = handle_lab_result(repos, result.order.id, DEMO_NOW)

        print(f"\n{SEPARATOR}")
        print("Phase 2 Results")
        print(SEPARATOR)
        print(f"  Units advanced from testing: {len(lab_result.advanced_lifecycles)}")
        for lc in lab_result.advanced_lifecycles:
            print(f"    {lc.id}: -> {lc.state.value}")

        print(f"\n  Reserves released: {len(lab_result.released_reserves)}")
        for inv_id in lab_result.released_reserves:
            inv = repos.inventory.get(inv_id)
            if inv:
                print(f"    {inv_id}: -> {inv.state.value}")

        print(f"\n  Next required event: {lab_result.next_event}")
        print(f"  Total events: {repos.events.count({'order_id': result.order.id})}")

    # -- Phase 3: Custody dispatch/receive + payment capture ---------------- #
    # Runs the custody-gated real capture when a gateway is present so the
    # full AUTHORIZE -> CAPTURE payment lifecycle is visible end-to-end.
    print(f"\n{SEPARATOR}")
    print("Phase 3: Custody Dispatch/Receive → Chain Verification → Payment Capture")
    print(SEPARATOR)

    orchestrator = OrchestratorAgent(repos)
    verify_results = orchestrator.run_custody_phase(result.order.id, DEMO_NOW)
    print(f"\n  Units verified: {len(verify_results)}")

    capture_results = orchestrator.run_payment_capture_phase(
        result.order.id, gateway=gateway, now=DEMO_NOW
    )
    print(f"\n  Allocations captured: {len(capture_results)}")
    for cr in capture_results:
        print(f"    {cr.allocation_id}: authorized=${cr.authorized_amount} "
            f"status={cr.status}")

    print(f"\n  Total events: {repos.events.count({'order_id': result.order.id})}")

    print(f"\n{SEPARATOR}")
    print("Demo complete.")
    print(SEPARATOR)


if __name__ == "__main__":
    main()
