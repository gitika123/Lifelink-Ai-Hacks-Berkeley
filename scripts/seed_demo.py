"""Reset and seed deterministic LifeLink demo data.

Usage:
    python scripts/seed_demo.py            # reset + seed
    python scripts/seed_demo.py --no-reset # seed without clearing first

Uses MongoDB Atlas when MONGODB_URI is set, otherwise a JSON dry-run store.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lifelink.fixtures import seed_dataset  # noqa: E402
from lifelink.persistence import build_repositories, get_database  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed LifeLink demo data")
    parser.add_argument(
        "--no-reset",
        action="store_true",
        help="Do not clear existing data before seeding",
    )
    args = parser.parse_args()

    db = get_database()
    print(f"[seed] backend = {db.backend}")

    if not args.no_reset:
        db.reset()
        print("[seed] cleared existing data")

    repos = build_repositories(db)
    dataset = seed_dataset(repos)
    print(
        "[seed] inserted: "
        f"{1} hospital, {len(dataset.centers)} centers, "
        f"{len(dataset.donors)} donors, {len(dataset.inventory)} inventory records, "
        f"{len(dataset.orders)} orders"
    )
    print("[seed] done")


if __name__ == "__main__":
    main()
