"""See the Stage 0 LLM agent skeleton run LIVE in dry mode.

Drives a Hospital ``LLMAgent`` through a Normal-flow conversation using a
SCRIPTED ``MockLlmClient`` (no network, no ASI:One, no credentials) against a
freshly seeded dry-run dataset. Prints the full transcript -- each agent turn,
each tool call, each tool result -- plus proof that the safety-critical
``allocate_units`` tool really drove the Orchestrator (a real persisted order +
allocations), all completely offline.

This is the mock-LLM "skeleton live" view: the propose -> validate -> execute
loop wired across persona (029) + memory (030) + agent loop (031) + tools (028).

Usage:
    python scripts/run_llm_agent_demo.py              # mock LLM (offline)
    python scripts/run_llm_agent_demo.py --live       # real ASI:One LLM
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

from lifelink.fixtures import seed_dataset  # noqa: E402
from lifelink.llm.agent import LLMAgent  # noqa: E402
from lifelink.llm.client import (  # noqa: E402
    LlmResponse,
    LlmToolCall,
    MockLlmClient,
    get_llm_client,
)
from lifelink.llm.memory import ConversationStore  # noqa: E402
from lifelink.llm.personas import load_persona  # noqa: E402
from lifelink.persistence import build_repositories  # noqa: E402
from lifelink.persistence.db import DryRunDatabase  # noqa: E402
from lifelink.runtime import load_env  # noqa: E402

SEP = "=" * 72
ORDER_ID = "ORD-DEMO-1"


def _scripted_client() -> MockLlmClient:
    """A mock 'reasoning trace': a Normal B+ request driven to allocation + payment."""
    return MockLlmClient(
        responses=[
            LlmResponse(
                text="Let me check our on-hand B+ stock first.",
                tool_calls=[
                    LlmToolCall(
                        name="check_inventory",
                        arguments={"hospital_id": "hosp-1", "blood_type": "B+"},
                    )
                ],
            ),
            LlmResponse(
                text="We're short -- finding centers with available tested B+.",
                tool_calls=[
                    LlmToolCall(
                        name="find_centers",
                        arguments={"blood_type": "B+", "mode": "normal"},
                    )
                ],
            ),
            LlmResponse(
                text="Allocating 5 units B+ through the Orchestrator (it enforces the rules).",
                tool_calls=[
                    LlmToolCall(
                        name="allocate_units",
                        arguments={
                            "order_id": ORDER_ID,
                            "hospital_id": "hosp-1",
                            "blood_type": "B+",
                            "units_needed": 5,
                            "deadline_hours": 72,
                            "mode": "normal",
                        },
                    )
                ],
            ),
            LlmResponse(
                text="Posting a payment link for the order total.",
                tool_calls=[
                    LlmToolCall(
                        name="create_payment_link",
                        arguments={
                            "amount": 1250.0,
                            "order_id": ORDER_ID,
                            "description": f"LifeLink order {ORDER_ID} (5u B+)",
                        },
                    )
                ],
            ),
            LlmResponse(
                text=(
                    f"Done. Order {ORDER_ID}: 5 units B+ allocated via the Orchestrator and "
                    "a payment link was posted. (All offline on the mock LLM + dry adapters.)"
                ),
            ),
        ]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run LLM agent demo (mock or live)")
    parser.add_argument("--live", action="store_true", help="Use real ASI:One LLM instead of mock")
    args = parser.parse_args()

    # Load environment if running live (for ASI1_API_KEY)
    if args.live:
        load_env(verbose=True)
        client = get_llm_client()
        mode = "LIVE (ASI:One)"
    else:
        client = _scripted_client()
        mode = "DRY (mock LLM)"

    db = DryRunDatabase()
    repos = build_repositories(db)
    dataset = seed_dataset(repos)

    print(f"\n{SEP}")
    print(f"LifeLink -- LLM Agent Skeleton (Stage 1, {mode} + dry adapters)")
    print(SEP)
    print(f"Backend: {db.backend}")
    print(f"Client: {type(client).__name__}")
    print(
        f"[seed] {len(dataset.centers)} centers, {len(dataset.donors)} donors, "
        f"{len(dataset.inventory)} inventory records"
    )

    persona = load_persona("hospital", "hosp-1", repos)
    print("\nPersona: hospital/hosp-1")
    print(f"Allowed tools: {', '.join(persona.allowed_tools) or '(none)'}")
    snippet = persona.system_prompt[:240].replace("\n", "\n  ")
    print("System prompt (first 240 chars):")
    print(f"  {snippet} ...")

    store = ConversationStore(db)
    agent = LLMAgent("hospital", "hosp-1", client=client, store=store, repos=repos)

    user_text = "Need 5 units B+ whole blood within 72 hours"
    print(f"\n{SEP}")
    print("Conversation (conv-demo)")
    print(SEP)
    print(f"[user]  {user_text}")

    reply = agent.handle("conv-demo", user_text)

    # Replay the persisted transcript so each tool call + result is visible.
    state = store.load("conv-demo")
    for turn in state.turns:
        role = getattr(turn, "role", "?")
        content = (getattr(turn, "content", "") or "").strip()
        if role == "tool":
            tool_name = getattr(turn, "tool_name", "?")
            print(f"  [tool:{tool_name}] -> {content[:280]}")
        elif role == "agent":
            print(f"[agent] {content}")

    print(f"\n{SEP}")
    print("Final reply")
    print(SEP)
    print(reply)

    # Prove the tools really drove the Orchestrator (real persisted state, not a mock).
    order = repos.orders.get(ORDER_ID)
    allocations = repos.allocations.list({"order_id": ORDER_ID})
    payments = repos.payments.list({"order_id": ORDER_ID})
    print(f"\n{SEP}")
    print("State written by the tools (real, via the Orchestrator)")
    print(SEP)
    status = getattr(getattr(order, "status", None), "value", None)
    found = "found" if order else "NOT FOUND"
    suffix = f" status={status}" if status else ""
    print(f"  Order {ORDER_ID}: {found}{suffix}")
    print(f"  Allocations: {len(allocations)}")
    for a in allocations:
        print(f"    {a.id}: center={a.center_id} units={a.units}")
    print(f"  Payments: {len(payments)}")
    print(SEP)


if __name__ == "__main__":
    main()
