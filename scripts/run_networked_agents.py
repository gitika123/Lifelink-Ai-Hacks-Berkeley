"""Run the networked chat-protocol agents (Step 2 of the agentic rebuild).

Local Bureau (default) — all agents in one process, driven by an initiator that
plays the ASI:One human. Proves the live Hospital -> Discovery -> Center ->
Donor chat flow with NO Agentverse:

    python scripts/run_networked_agents.py
    python scripts/run_networked_agents.py --text "We need 8 units of A- within 72 hours."

Print the seed-derived address book (paste into Agentverse / .env overrides):

    python scripts/run_networked_agents.py --addresses

Agentverse mailbox — start one agent per process (set LIFELINK_AGENTVERSE_MAILBOX=1
and AGENTVERSE_API_KEY, list the agent ids in LIFELINK_AGENTVERSE_HOSTED_AGENTS):

    python scripts/run_networked_agents.py --start hospital
    python scripts/run_networked_agents.py --start discovery
    python scripts/run_networked_agents.py --start center-1
    python scripts/run_networked_agents.py --start donor-1
"""

from __future__ import annotations

import argparse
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
from lifelink.fixtures.demo_data import seed_agentic_demo  # noqa: E402

DEFAULT_REQUEST = "We need 8 units of A- within 72 hours."


def print_addresses() -> None:
    from agents.config import (
        CENTER_CONFIGS,
        DONOR_CONFIGS,
        calendar_agent_address,
        center_address,
        discovery_address,
        donor_address,
        hospital_address,
        slack_agent_address,
    )

    print("Seed-derived address book:")
    print(f"  hospital (hosp-1) : {hospital_address('hosp-1')}")
    print(f"  discovery         : {discovery_address()}")
    for c in CENTER_CONFIGS:
        print(f"  {c['center_id']}          : {center_address(c['center_id'])}")
    for d in DONOR_CONFIGS:
        print(f"  {d['donor_id']}           : {donor_address(d['donor_id'])}")
    print(f"  slack             : {slack_agent_address()}")
    print(f"  calendar          : {calendar_agent_address()}")


def purge_and_seed() -> None:
    """Delete the JSON stores, then reseed the engineered scenario from scratch."""
    import os

    for env_key, default in (
        ("LIFELINK_DRYRUN_PATH", ".lifelink_ops.json"),
        ("LIFELINK_PHI_JSON_PATH", ".lifelink_phi.json"),
    ):
        path = os.environ.get(env_key, default)
        if path and os.path.exists(path):
            os.remove(path)
            print(f"Purged {path}")
        else:
            print(f"(no file at {path})")

    db, repos = get_shared_db_and_repos()
    ds = seed_agentic_demo(db, repos)
    print(
        f"Seeded: {len(ds.hospitals)} hospital, {len(ds.centers)} centers, "
        f"{len(ds.donors)} donors, {len(ds.inventory)} inventory lots."
    )
    print("Scenario: 8u A- within 72h -> center-1 is the only rational choice.")


def start_one(agent_id: str, repos) -> None:
    from agents.config import CENTER_CONFIGS, DONOR_CONFIGS
    from agents.networked_agents import (
        create_networked_calendar,
        create_networked_center,
        create_networked_discovery,
        create_networked_donor,
        create_networked_hospital,
        create_networked_slack,
    )

    if agent_id == "hospital":
        agent = create_networked_hospital(repos)
    elif agent_id == "discovery":
        agent = create_networked_discovery(repos)
    elif agent_id == "slack":
        agent = create_networked_slack()
    elif agent_id == "calendar":
        agent = create_networked_calendar()
    elif agent_id.startswith("center-"):
        port = next(c["port"] for c in CENTER_CONFIGS if c["center_id"] == agent_id)
        agent = create_networked_center(repos, agent_id, port)
    elif agent_id.startswith("donor-"):
        port = next(d["port"] for d in DONOR_CONFIGS if d["donor_id"] == agent_id)
        agent = create_networked_donor(repos, agent_id, port)
    else:
        print(f"Unknown agent id: {agent_id}")
        return
    print(f"Starting {agent_id} | address={agent.address}")
    agent.run()


def main() -> int:
    load_env()
    parser = argparse.ArgumentParser(description="Run the networked chat agents.")
    parser.add_argument("--text", default=DEFAULT_REQUEST, help="Opening clinician request.")
    parser.add_argument("--addresses", action="store_true", help="Print the address book and exit.")
    parser.add_argument("--start", metavar="AGENT_ID", help="Start a single agent (mailbox).")
    parser.add_argument(
        "--purge", action="store_true",
        help="Wipe operational + PHI JSON stores, reseed the scenario, and exit.",
    )
    args = parser.parse_args()

    if args.addresses:
        print_addresses()
        return 0

    if args.purge:
        purge_and_seed()
        return 0

    # --start attaches to the ALREADY-seeded store (run --purge first). It must
    # NOT reseed: several agent processes resetting the shared JSON would race.
    if args.start:
        _, repos = get_shared_db_and_repos()
        start_one(args.start, repos)
        return 0

    db, repos = get_shared_db_and_repos()
    seed_agentic_demo(db, repos)
    print("Seeded engineered scenario (8u A- <72h; center-1 wins).")

    from agents.networked_agents import build_networked_bureau

    print("Starting local Bureau: hospital + discovery + 3 centers + 3 donors + initiator.")
    print("Watch the logs for the Hospital -> Discovery -> Center -> Donor chat. Ctrl+C to stop.\n")
    bureau = build_networked_bureau(repos, args.text)
    bureau.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
