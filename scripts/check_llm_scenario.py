"""Live-LLM smoke check for the agentic hospital messages.

Exercises the REAL ASI:One calls (no mocks) for the new agentic pieces against
an isolated in-memory seed, so it never touches the running agents' store:

* explicit ABO/Rh compatibility message (before Discovery),
* discovery summary with the compatible-substitute highlight + UCP inventory,
* agentic order-placed message,
* agentic follow-up Q&A with retained context.

Run:  python scripts/check_llm_scenario.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from lifelink.runtime import load_env  # noqa: E402

load_env()

from agents import networked_chat as nc  # noqa: E402
from agents.networked_flow import NetworkedFlow  # noqa: E402
from lifelink.fixtures.demo_data import DEMO_NOW, seed_agentic_demo  # noqa: E402
from lifelink.persistence.db import DryRunDatabase  # noqa: E402
from lifelink.persistence.repositories import build_repositories  # noqa: E402


def main() -> int:
    db = DryRunDatabase(None)
    repos = build_repositories(db)
    seed_agentic_demo(db, repos)
    flow = NetworkedFlow(repos, now=DEMO_NOW)

    request, rfq = flow.hospital_intake("We need 4 units of A- within 72 hours.")

    print("=" * 70)
    print("1) COMPATIBILITY MESSAGE (live LLM, shown before Discovery)")
    print("-" * 70)
    print(nc._compatibility_message(request))

    recommended, hop = flow.discovery_rank(request, rfq.payload)
    offer = nc._recommended_offer(hop.payload, recommended) or {}
    total = round(float(offer.get("price_per_unit", 0.0)) * request.units_needed, 2)
    print(f"\n[discovery recommended: {recommended} | total ${total:.2f}]")

    print("\n" + "=" * 70)
    print("2) UCP INVENTORY FACTS (grounded, fed to the summary)")
    print("-" * 70)
    lines, note = nc._ucp_inventory_facts(repos, recommended, request)
    print("inventory lines:", lines)
    print("substitute note:", note)

    print("\n" + "=" * 70)
    print("3) DISCOVERY SUMMARY (live LLM: substitute highlight + UCP inventory)")
    print("-" * 70)
    print(nc._summarize_discovery(hop.payload, recommended, request, total, repos))

    print("\n" + "=" * 70)
    print("4) ORDER-PLACED MESSAGE (live LLM, no donor logistics)")
    print("-" * 70)
    print(nc._order_placed_message(request, recommended, total))

    print("\n" + "=" * 70)
    print("5) FOLLOW-UP Q&A (live LLM, retained context)")
    print("-" * 70)
    ctx = {
        "order_id": "ORD-demo", "units": request.units_needed,
        "blood_type": request.blood_type.value, "recommended": recommended,
        "total": total, "status": "placed",
    }
    print(nc._answer_question("how much was it and which center fulfilled it?", ctx))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
