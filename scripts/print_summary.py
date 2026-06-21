"""Print a summary of seeded hospital, centers, donors, and inventory.

Usage:
    python scripts/print_summary.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lifelink.persistence import build_repositories, get_database  # noqa: E402


def main() -> None:
    db = get_database()
    repos = build_repositories(db)
    print(f"[summary] backend = {db.backend}\n")

    hospitals = repos.hospitals.list()
    print(f"Hospitals ({len(hospitals)}):")
    for h in hospitals:
        print(f"  - {h.id}: {h.name} @ {h.location} | stock={h.stock} par={h.par_levels}")

    centers = repos.centers.list()
    print(f"\nCenters ({len(centers)}):")
    for c in centers:
        print(f"  - {c.id}: {c.name} @ {c.location} | donors={c.donor_ids} sla={c.sla_config}")

    donors = repos.donors.list()
    print(f"\nDonors ({len(donors)}):")
    for d in donors:
        last = d.last_donation.date().isoformat() if d.last_donation else "never"
        print(
            f"  - {d.id}: {d.blood_type.value} | last_donation={last} "
            f"deferrals={d.deferrals} available={d.available}"
        )

    inventory = repos.inventory.list()
    print(f"\nInventory ({len(inventory)}):")
    for u in inventory:
        print(
            f"  - {u.id}: {u.owner_type}:{u.owner_id} {u.blood_type.value} "
            f"x{u.units} [{u.state.value}] tested={u.tested}"
        )

    orders = repos.orders.list()
    print(f"\nOrders ({len(orders)}):")
    for o in orders:
        print(
            f"  - {o.id}: {o.mode.value} {o.units_needed}x {o.blood_type.value} "
            f"by {o.deadline.isoformat()} [{o.status.value}]"
        )


if __name__ == "__main__":
    main()
