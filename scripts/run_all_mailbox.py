"""Start all the LifeLink mailbox agents together for the ASI:One demo.

Unlike the local Bureau (one process, in-process transport), Agentverse **mailbox**
agents must each run as their OWN process — each binds its own port and opens its
own mailbox connection to Agentverse so ASI:One can reach it by address. This
launcher spawns one ``run_networked_agents.py --start <id>`` subprocess per agent
and shuts them all down together on Ctrl+C.

Prereqs (in ``.env``):
    LIFELINK_AGENTVERSE_MAILBOX=1
    AGENTVERSE_API_KEY=...
    LIFELINK_LLM_AGENTS=1
    ASI1_API_KEY=...
    STRIPE_SECRET_KEY / SLACK_WEBHOOK_URL / GOOGLE_OAUTH_ACCESS_TOKEN  (for side effects)

Seed the scenario first (the agents attach to the already-seeded store; they must
not each reseed), or pass ``--seed`` to do it once here before launching::

    python scripts/run_networked_agents.py --purge      # or: --seed below

Run::

    python scripts/run_all_mailbox.py            # core 6 agents (the demo path)
    python scripts/run_all_mailbox.py --all      # + center-2/3 and donor-2/3
    python scripts/run_all_mailbox.py --seed     # purge+seed once, then launch
    python scripts/run_all_mailbox.py --agents hospital,discovery,slack,calendar

All agent logs stream into THIS terminal (each line is prefixed by its agent name,
e.g. ``[lifelink-slack]``). Press Ctrl+C once to stop every agent cleanly.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RUNNER = str(REPO / "scripts" / "run_networked_agents.py")

# Core set for the engineered demo: discovery reads inventory from the store, so
# center-2/3 and donor-2/3 need not be live for the 8u-A- -> center-1 scenario.
CORE_AGENTS = ["hospital", "discovery", "center-1", "donor-1", "slack", "calendar"]
EXTRA_AGENTS = ["center-2", "center-3", "donor-2", "donor-3"]

# Stagger startup so mailbox handshakes / Almanac registrations don't collide.
STAGGER_SECONDS = 2.5


def _seed_once() -> None:
    print("[launcher] purging + seeding the engineered scenario ...")
    subprocess.run([sys.executable, RUNNER, "--purge"], cwd=str(REPO), check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Start all LifeLink mailbox agents together.")
    parser.add_argument("--all", action="store_true",
                        help="Also start center-2/3 and donor-2/3 (default: core 6 only).")
    parser.add_argument("--agents", default="",
                        help="Comma-separated agent ids to start (overrides the defaults).")
    parser.add_argument("--seed", action="store_true",
                        help="Purge + reseed the scenario once before launching.")
    args = parser.parse_args()

    if args.agents.strip():
        agent_ids = [a.strip() for a in args.agents.split(",") if a.strip()]
    else:
        agent_ids = CORE_AGENTS + (EXTRA_AGENTS if args.all else [])

    if args.seed:
        _seed_once()

    print("=" * 70)
    print(f"Launching {len(agent_ids)} mailbox agents: {', '.join(agent_ids)}")
    print("Each connects to Agentverse via mailbox. Chat the hospital from ASI:One.")
    print("Press Ctrl+C to stop all agents.")
    print("=" * 70)

    procs: list[tuple[str, subprocess.Popen]] = []
    for aid in agent_ids:
        print(f"[launcher] starting {aid} ...")
        proc = subprocess.Popen([sys.executable, RUNNER, "--start", aid], cwd=str(REPO))
        procs.append((aid, proc))
        time.sleep(STAGGER_SECONDS)

    reported: set[str] = set()
    try:
        while True:
            time.sleep(1.0)
            for aid, proc in procs:
                if proc.poll() is not None and aid not in reported:
                    reported.add(aid)
                    print(f"[launcher] agent '{aid}' exited early with code {proc.returncode} "
                          f"(check for a port conflict or missing env).")
            if all(proc.poll() is not None for _, proc in procs):
                print("[launcher] all agents have exited.")
                break
    except KeyboardInterrupt:
        print("\n[launcher] Ctrl+C received — stopping all agents ...")
    finally:
        for _aid, proc in procs:
            if proc.poll() is None:
                proc.terminate()
        for _aid, proc in procs:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        print("[launcher] all agents stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
