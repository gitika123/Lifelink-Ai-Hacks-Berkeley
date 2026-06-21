"""Run the agentic networked blood-procurement flow LOCALLY (direct resolution).

This is Step 1 of the networked rebuild: the whole conversation
Hospital -> Discovery -> Center -> Donor resolves in-process with NO network, so
you can see and test the exact decisions the Agentverse agents will make once
registered. The live uAgents Chat-Protocol handlers reuse the SAME decision core
(``agents.networked_flow.NetworkedFlow``), so this mirrors the hosted behavior.

Usage:
    python scripts/run_networked_local.py
    python scripts/run_networked_local.py --text "We need 8 units of A- within 72 hours."
    python scripts/run_networked_local.py --json        # show embedded lifelink-json payloads
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lifelink.runtime import load_env  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

from agents.shared import get_shared_db_and_repos  # noqa: E402
from agents.networked_flow import run_local_flow  # noqa: E402
from lifelink.fixtures.demo_data import seed_agentic_demo  # noqa: E402

DEFAULT_REQUEST = "We need 8 units of A- within 72 hours."


def main() -> int:
    load_env()
    parser = argparse.ArgumentParser(description="Run the local networked flow.")
    parser.add_argument("--text", default=DEFAULT_REQUEST, help="Clinician request text.")
    parser.add_argument("--hospital", default="hosp-1", help="Requesting hospital id.")
    parser.add_argument(
        "--json", action="store_true", help="Print the embedded lifelink-json payload per hop."
    )
    args = parser.parse_args()

    db, repos = get_shared_db_and_repos()
    # Wipe + reseed the engineered scenario so every run is repeatable.
    seed_agentic_demo(db, repos)
    print("Seeded engineered scenario (8u A- <72h; center-1 is the rational choice).\n")

    result = run_local_flow(repos, args.text, hospital_id=args.hospital)

    print(f"Order: {result.order_id}")
    print("=" * 72)
    for i, hop in enumerate(result.hops, 1):
        print(f"[{i}] {hop.frm}  ->  {hop.to}")
        print(f"    {hop.text}")
        if args.json:
            print(f"    lifelink-json: {json.dumps(hop.payload)}")
        print()
    print("=" * 72)
    print(f"Recommended center : {result.recommended_center}")
    print(f"Replenishment donor: {result.chosen_donor}")
    print(f"Donor accepted     : {result.donor_accepted}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
