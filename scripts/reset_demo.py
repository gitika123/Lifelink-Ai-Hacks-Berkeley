"""Reset and seed deterministic LifeLink demo data (Issue 007).

A single repeatable command for demo rehearsal: clears the configured store,
seeds the deterministic dataset, and prints a one-line summary a judge can
scan. Use this before every Normal and Emergency rehearsal so the demo starts
from a known state.

Usage:
    python scripts/reset_demo.py

Uses MongoDB Atlas when MONGODB_URI is set, otherwise a JSON dry-run store.
This is a thin, clearly-named wrapper around ``seed_demo.py`` (reset + seed)
plus a summary print so the runbook can point at one command.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

from lifelink.fixtures import seed_dataset  # noqa: E402
from lifelink.persistence import build_repositories, get_database  # noqa: E402


def main() -> None:
    db = get_database()
    print(f"[reset] backend = {db.backend}")
    db.reset()
    print("[reset] cleared existing data")

    repos = build_repositories(db)
    dataset = seed_dataset(repos)
    print(
        "[seed] inserted: "
        f"1 hospital, {len(dataset.centers)} centers, "
        f"{len(dataset.donors)} donors, {len(dataset.inventory)} inventory records, "
        f"{len(dataset.orders)} orders"
    )
    print("[reset] demo state is now deterministic and ready for rehearsal.")


if __name__ == "__main__":
    main()
