"""Run the LifeLink Normal SLA demo with local uAgents (Issue 005).

Two modes:

1. **Direct mode** (default, no uAgents required):
   ``python scripts/run_agent_demo.py --direct``
   All agents run in-process. The Orchestrator calls their methods directly
   using the same message schemas. This is the reliable fallback.

2. **uAgents mode** (requires ``pip install uagents``):
   ``python scripts/run_agent_demo.py --uagents``
   Agents are created as real uAgents. Start them in separate terminals:
   ``python scripts/run_agent_demo.py --start-hospital``
   ``python scripts/run_agent_demo.py --start-orchestrator``
   etc. Then run the demo:
   ``python scripts/run_agent_demo.py --run``

Usage:
    python scripts/run_agent_demo.py                    # direct mode (default)
    python scripts/run_agent_demo.py --direct           # explicit direct mode
    python scripts/run_agent_demo.py --text "Need 5 units B+ within 72 hours"
    python scripts/run_agent_demo.py --donate "I want to donate blood, I'm O+"
        # donor onboarding demo (Issue 015)
    python scripts/run_agent_demo.py --uagents          # show uAgents mode info
    python scripts/run_agent_demo.py --start-all        # start all 13 agents in a Bureau
    python scripts/run_agent_demo.py --start-hospital   # start hospital uAgent (Chat Protocol)
    python scripts/run_agent_demo.py --start-orchestrator
    python scripts/run_agent_demo.py --start-discovery
    python scripts/run_agent_demo.py --start-payment
    python scripts/run_agent_demo.py --start-custody
    python scripts/run_agent_demo.py --start-center center-1
    python scripts/run_agent_demo.py --start-donor donor-1
    python scripts/run_agent_demo.py --start-donor-personal
        # start Donor Personal Agent (Issue 015)
    python scripts/run_agent_demo.py --chat "Need 5 units B+ within 72 hours"
        # ASI:One front door, in-process (Authorize/Capture logs)
    python scripts/run_agent_demo.py --send-chat "Need 5 units B+ within 72 hours"
        # uAgents network stand-in (needs --start-hospital)
    python scripts/run_agent_demo.py --list-agents
        # list all agent configs + Agentverse mailbox status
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

from agents.config import (  # noqa: E402
    CENTER_CONFIGS,
    CUSTODY_AGENT_NAME,
    CUSTODY_AGENT_PORT,
    DISCOVERY_AGENT_NAME,
    DISCOVERY_AGENT_PORT,
    DONOR_CONFIGS,
    HOSPITAL_AGENT_NAME,
    HOSPITAL_AGENT_PORT,
    HOSPITAL_CONFIGS,
    ORCHESTRATOR_AGENT_NAME,
    ORCHESTRATOR_AGENT_PORT,
    PAYMENT_AGENT_NAME,
    PAYMENT_AGENT_PORT,
    agentverse_hosted_agents,
    agentverse_mailbox_enabled,
)
from agents.donor_onboarding_agent import DonorOnboardingAgent  # noqa: E402
from agents.hospital_agent import HospitalAgent  # noqa: E402
from agents.orchestrator_agent import OrchestratorAgent  # noqa: E402
from agents.shared import get_shared_db_and_repos, get_shared_repos  # noqa: E402

from lifelink.adapters.payment_gateway import get_payment_gateway  # noqa: E402
from lifelink.fixtures import DEMO_NOW, seed_dataset  # noqa: E402
from lifelink.persistence import build_repositories, get_database  # noqa: E402

SEPARATOR = "=" * 72


def run_direct_demo(text: str | None = None, no_reset: bool = False) -> None:
    """Run the Normal SLA demo in direct mode (all agents in-process)."""
    db = get_database()
    gateway = get_payment_gateway()
    print(f"\n{SEPARATOR}")
    print("LifeLink — Normal SLA Multi-Agent Demo (Direct Mode)")
    print(SEPARATOR)
    print(f"Backend: {db.backend}")
    print(f"Payment gateway: {gateway.backend}")

    if not no_reset:
        db.reset()
        print("[seed] Cleared existing data")

    repos = build_repositories(db)
    dataset = seed_dataset(repos)
    print(f"[seed] {len(dataset.centers)} centers, {len(dataset.donors)} donors, "
          f"{len(dataset.inventory)} inventory records\n")

    # Build the orchestrator with all sub-agents.
    orchestrator = OrchestratorAgent(repos)

    # Build the request.
    if text:
        raw_request = text
        hospital_id = "hosp-1"
    else:
        raw_request = {
            "hospital_id": "hosp-1",
            "blood_type": "B+",
            "component": "whole",
            "units_needed": 5,
            "deadline_hours": 72,
            "mode": "normal",
        }
        hospital_id = None  # Structured request includes hospital_id.

    # Phase 1: Request -> Allocation -> Donor -> Reserve -> Payment
    print(f"{SEPARATOR}")
    print("Phase 1: Request -> Discovery -> Offers -> Allocation -> Donor -> Payment")
    print(SEPARATOR)

    result = orchestrator.run_normal_flow(
        raw_request, DEMO_NOW, hospital_id=hospital_id,
        gateway=gateway,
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
              f"units={line.units} source={line.source.value} "
              f"price={line.price_per_unit}/u")
    print()

    for dd in result.donor_decisions:
        status = "ACCEPTED" if dd.auto_accepted else "REJECTED"
        reasons = f" ({', '.join(dd.reasons)})" if dd.reasons else ""
        print(f"  Donor {dd.donor_id} @ {dd.center_id}: {status}{reasons}")
    print()

    # Show FET fees (dual-rail economy).
    fet_fees = repos.fet_fees.list({"order_id": result.order.id})
    print(f"  FET fees recorded: {len(fet_fees)}")
    for fee in fet_fees:
        print(f"    {fee.id}: ${fee.amount_fet} status={fee.status} "
              f"center={fee.center_id} tx_hash={fee.tx_hash}")
    print()

    # Show payments.
    payments = repos.payments.list({"order_id": result.order.id})
    print(f"  Payments: {len(payments)}")
    for p in payments:
        print(f"    {p.id}: ${p.authorized_amount} status={p.status.value} "
            f"intent={p.payment_intent_id}")
    print()

    print(f"  Next required event: {result.next_event}")

    # Phase 2: LAB_RESULT_RECEIVED
    if result.next_event == "LAB_RESULT_RECEIVED":
        print(f"\n{SEPARATOR}")
        print("Phase 2: LAB_RESULT_RECEIVED -> Release Reserve -> Ready for Dispatch")
        print(SEPARATOR)

        lab_result = orchestrator.run_lab_result_phase(result.order.id, DEMO_NOW)

        print(f"\n  Units advanced: {len(lab_result.advanced_lifecycles)}")
        print(f"  Reserves released: {len(lab_result.released_reserves)}")
        print(f"  Next required event: {lab_result.next_event}")

    # Phase 3: Custody dispatch/receive
    print(f"\n{SEPARATOR}")
    print("Phase 3: Custody Dispatch -> Receive -> Verify")
    print(SEPARATOR)

    verify_results = orchestrator.run_custody_phase(result.order.id, DEMO_NOW)

    print(f"\n  Units verified: {len(verify_results)}")
    for vr in verify_results:
        status = "OK" if vr.ok else f"FAIL: {vr.reason}"
        print(f"    {vr.unit_id}: {status}")

    # Phase 4: Payment capture
    print(f"\n{SEPARATOR}")
    print("Phase 4: Payment Capture (verified units only)")
    print(SEPARATOR)

    capture_results = orchestrator.run_payment_capture_phase(
        result.order.id, gateway=gateway, now=DEMO_NOW
    )

    print(f"\n  Allocations processed: {len(capture_results)}")
    for cr in capture_results:
        print(f"    {cr.allocation_id}: ${cr.authorized_amount} status={cr.status}")

    # Final summary
    print(f"\n{SEPARATOR}")
    print("Demo Summary")
    print(SEPARATOR)

    event_count = repos.events.count({"order_id": result.order.id})
    print(f"  Events logged: {event_count}")
    print(f"  FET fees: {len(fet_fees)} (dual-rail: Stripe + FET)")
    print(f"  Custody receipts: {repos.receipts.count({'order_id': result.order.id})}")
    print(f"  UCP checkouts: {repos.ucp_checkouts.count({'order_id': result.order.id})}")

    print(f"\n{SEPARATOR}")
    print("Demo complete. All agent handoffs logged above.")
    print(SEPARATOR)


def run_direct_chat(text: str, hospital_id: str | None = None) -> None:
    """Run the ASI:One chat front door in-process with a live payment gateway.

    This is the standalone ``--chat`` path: it builds a ``HospitalAgent`` with
    ``get_payment_gateway()`` (Stripe when ``STRIPE_SECRET_KEY`` is set, else
    the dry-run gateway) and calls ``handle_chat_text`` directly so the full
    authorize -> capture orchestration runs and the agent handoff logs
    (AUTHORIZE / CAPTURE / Finalize) are visible — no separate running agent
    process required. ``load_env()`` has already run in ``main()`` so the
    gateway picks up real credentials.

    Args:
        text: Chat message text
        hospital_id: Hospital ID (default: hosp-1)
    """
    hospital_id = hospital_id or "hosp-1"  # Default to hosp-1 for backward compatibility
    db = get_database()
    gateway = get_payment_gateway()
    print(f"\n{SEPARATOR}")
    print("LifeLink — ASI:One Chat Front Door (Direct, in-process)")
    print(SEPARATOR)
    print(f"Backend: {db.backend}")
    print(f"Payment gateway: {gateway.backend}")
    print(f"Agentverse mailbox enabled: {agentverse_mailbox_enabled()}")
    print(f"Hospital: {hospital_id}")

    db.reset()
    print("[seed] Cleared existing data")
    repos = build_repositories(db)
    seed_dataset(repos)
    print("[seed] dataset loaded\n")

    # Live construction site: inject the gateway into the Hospital Agent so
    # the chat front door runs the real authorize/capture path.
    # Issue 012 + 017: also wire a Courier agent + FET ledger so the chat front
    # door runs the on-chain FET logistics payment at dispatch, with the
    # courier ETA computed via the Geo/Maps MCP client (real MCP server over
    # stdio when ``mcp`` is installed, seeded offline fallback otherwise). The
    # courier gets ``repos`` so it can look up pickup/delivery coordinates.
    import os as _os  # noqa: E402

    from agents.courier_agent import CourierAgent  # noqa: E402

    from lifelink.adapters.fet_ledger import DryRunFetLedger, get_fet_ledger  # noqa: E402

    courier_address = _os.environ.get("FET_COURIER_ADDRESS", "").strip()
    fet_ledger = get_fet_ledger()
    # Fund the dry-run paying wallet so the simulated balance math is visible.
    if isinstance(fet_ledger, DryRunFetLedger):
        fet_ledger.fund(f"hospital-{hospital_id}", 10.0)
    courier = CourierAgent("courier-1", fet_address=courier_address, repos=repos)
    hospital = HospitalAgent(
        hospital_id, repos, gateway=gateway, courier=courier, fet_ledger=fet_ledger,
    )

    print(f"{SEPARATOR}")
    print(f"Hospital agent address= (direct, in-process) | mailbox="
          f"{'enabled' if agentverse_mailbox_enabled() else 'local'}")
    print(f"ASI:One chat text: {text!r}")
    print(SEPARATOR)

    reply = hospital.handle_chat_text(text, DEMO_NOW)

    print(f"\n{SEPARATOR}")
    print("Hospital Agent reply (ASI:One):")
    print(SEPARATOR)
    print(reply)
    print(f"\n{SEPARATOR}")
    print("Chat flow complete. Authorize/Capture handoff logs above.")
    print(SEPARATOR)


def list_agents() -> None:
    """Print all agent configurations."""
    print(f"\n{SEPARATOR}")
    print("LifeLink Agent Configuration (11 agents)")
    print(SEPARATOR)
    print(f"\n  Hospital Agents ({len(HOSPITAL_CONFIGS)}):")
    for h in HOSPITAL_CONFIGS:
        print(f"    {h['hospital_id']}: {h['name']} ({h['location']}) @ port {h['port']}")
    print(f"  Orchestrator: {ORCHESTRATOR_AGENT_NAME} @ port {ORCHESTRATOR_AGENT_PORT}")
    print(f"  Discovery: {DISCOVERY_AGENT_NAME} @ port {DISCOVERY_AGENT_PORT}")
    print(f"  Payment:   {PAYMENT_AGENT_NAME} @ port {PAYMENT_AGENT_PORT}")
    print(f"  Custody:   {CUSTODY_AGENT_NAME} @ port {CUSTODY_AGENT_PORT}")
    print(f"\n  Center Agents ({len(CENTER_CONFIGS)}):")
    for c in CENTER_CONFIGS:
        print(f"    {c['center_id']}: {c['name']} @ port {c['port']}")
    print(f"\n  Donor Agents ({len(DONOR_CONFIGS)}):")
    for d in DONOR_CONFIGS:
        print(f"    {d['donor_id']} @ {d['center_id']} @ port {d['port']}")

    # Agentverse hosting readiness — lets the operator confirm config before
    # going live (Issue 007 Part 3).
    mailbox_on = agentverse_mailbox_enabled()
    hosted = agentverse_hosted_agents()
    print(f"\n  Agentverse mailbox enabled: {mailbox_on}")
    if mailbox_on:
        print(f"  Hosted agents (mailbox): {sorted(hosted) if hosted else '(none)'}")
    else:
        print("  Hosted agents (mailbox): (local-only — set "
              "LIFELINK_AGENTVERSE_MAILBOX=1 + AGENTVERSE_API_KEY to enable)")
    print()


def start_single_agent(agent_name: str, center_id: str | None = None,
                       donor_id: str | None = None, hospital_id: str | None = None) -> None:
    """Start a single wired uAgent in its own process.

    Uses the ``create_*`` factories in ``agents.uagents_wrappers`` so real
    message handlers (and the Hospital Chat Protocol) are registered.
    """
    try:
        from agents.uagents_wrappers import (  # noqa: F401
            create_center_agent,
            create_custody_agent,
            create_discovery_agent,
            create_donor_agent,
            create_donor_personal_agent,
            create_hospital_agent,
            create_orchestrator_agent,
            create_payment_agent,
        )
    except ImportError as err:
        print(f"ERROR: uagents is not installed ({err}).")
        print("Install with: pip install uagents")
        print("Or run in direct mode: python scripts/run_agent_demo.py --direct")
        return

    repos = get_shared_repos()

    if agent_name == "hospital":
        # Hospital chat front door (Issue 010): seeding is an idempotent
        # startup-once action inside create_hospital_agent, NOT a per-request
        # reset. The db handle is accepted for backward compatibility but no
        # longer triggers a reseed on every ASI:One message.
        # Issue 019: support multiple hospitals via hospital_id parameter
        hospital_id = hospital_id or "hosp-1"  # Default to hosp-1 for backward compatibility
        cfg = next((h for h in HOSPITAL_CONFIGS if h["hospital_id"] == hospital_id), None)
        if cfg is None:
            print(f"ERROR: Unknown hospital_id '{hospital_id}'")
            print(f"Available hospitals: {', '.join(h['hospital_id'] for h in HOSPITAL_CONFIGS)}")
            return
        db, repos = get_shared_db_and_repos()
        agent = create_hospital_agent(repos, hospital_id, port=cfg["port"], db=db)
    elif agent_name == "orchestrator":
        agent = create_orchestrator_agent(repos)
    elif agent_name == "discovery":
        agent = create_discovery_agent(repos)
    elif agent_name == "payment":
        agent = create_payment_agent(repos)
    elif agent_name == "custody":
        agent = create_custody_agent(repos)
    elif agent_name == "center" and center_id:
        cfg = next((c for c in CENTER_CONFIGS if c["center_id"] == center_id), None)
        if cfg is None:
            print(f"ERROR: Unknown center_id '{center_id}'")
            return
        agent = create_center_agent(center_id, cfg["port"], repos)
    elif agent_name == "donor" and donor_id:
        cfg = next((d for d in DONOR_CONFIGS if d["donor_id"] == donor_id), None)
        if cfg is None:
            print(f"ERROR: Unknown donor_id '{donor_id}'")
            return
        agent = create_donor_agent(donor_id, cfg["center_id"], cfg["port"], repos)
    elif agent_name == "donor-personal":
        agent = create_donor_personal_agent(repos)
    else:
        print(f"ERROR: Unknown agent '{agent_name}'")
        return

    print(f"Starting {agent.name}...")
    print(f"  Agent address: {agent.address}")
    agent.run()


def start_all_agents() -> None:
    """Start all wired uAgents in one process via a Bureau.

    This is the documented way to start all agents locally for the uAgents-mode
    demo. Each agent has real message handlers registered; the Hospital Agents
    also include the Chat Protocol so ASI:One (or a local ChatMessage sender)
    can message them.

    Issue 019: Now starts multiple hospital agents (one per HOSPITAL_CONFIG).
    """
    try:
        from agents.uagents_wrappers import create_all_agents
        from uagents import Bureau
    except ImportError as err:
        print(f"ERROR: uagents is not installed ({err}).")
        print("Install with: pip install uagents")
        print("Or run in direct mode: python scripts/run_agent_demo.py --direct")
        return

    repos = get_shared_repos()
    agents = create_all_agents(repos)  # Issue 019: creates all hospital agents

    # Use the first hospital's port for the Bureau endpoint
    first_hospital_port = HOSPITAL_CONFIGS[0]["port"] if HOSPITAL_CONFIGS else HOSPITAL_AGENT_PORT
    bureau = Bureau(port=first_hospital_port, endpoint=f"http://127.0.0.1:{first_hospital_port}/submit")
    for agent in agents:
        bureau.add(agent)

    print(f"Starting {len(agents)} agents in a Bureau on port {first_hospital_port}...")
    print(
        f"Hospital Agents ({len(HOSPITAL_CONFIGS)}): "
        f"each includes the Chat Protocol (ASI:One front door)."
    )
    for h in HOSPITAL_CONFIGS:
        print(f"  - {h['hospital_id']}: {h['name']} @ port {h['port']}")
    bureau.run()


def send_chat_message(
    text: str,
    hospital_address: str | None = None,
    hospital_id: str | None = None,
) -> None:
    """Send a ChatMessage to the Hospital Agent and print the reply.

    This is a local ASI:One-stand-in: it builds a minimal uAgent that sends one
    ChatMessage to the Hospital Agent's address and waits for the ChatMessage
    reply. Use this to rehearse the ASI:One flow without a hosted agent.

    Args:
        text: Chat message text
        hospital_address: Explicit hospital agent address (overrides hospital_id)
        hospital_id: Hospital ID to send to (default: hosp-1)
    """
    try:
        from uagents import Agent, Context
        from uagents_core.contrib.protocols.chat import (
            ChatAcknowledgement,
            ChatMessage,
            TextContent,
        )
    except ImportError as err:
        print(f"ERROR: uagents is not installed ({err}).")
        print("Install with: pip install uagents")
        return

    from datetime import datetime
    from uuid import uuid4

    # Determine hospital address: explicit > hospital_id > default
    if hospital_address:
        addr = hospital_address
    elif hospital_id:
        cfg = next((h for h in HOSPITAL_CONFIGS if h["hospital_id"] == hospital_id), None)
        if cfg is None:
            print(f"ERROR: Unknown hospital_id '{hospital_id}'")
            print(f"Available hospitals: {', '.join(h['hospital_id'] for h in HOSPITAL_CONFIGS)}")
            return
        addr = f"agent1qhospital-{hospital_id}@http://127.0.0.1:{cfg['port']}"
    else:
        # Default to first hospital (hosp-1)
        cfg = HOSPITAL_CONFIGS[0] if HOSPITAL_CONFIGS else {
            "hospital_id": "hosp-1",
            "port": HOSPITAL_AGENT_PORT,
        }
        addr = f"agent1q{HOSPITAL_AGENT_NAME}@http://127.0.0.1:{cfg['port']}"

    sender = Agent(
        name="lifelink-chat-sender",
        seed="lifelink-chat-sender-seed",
        port=0,
    )

    sender_storage: dict = {"reply": None, "got_ack": False}

    @sender.on_event("startup")
    async def _startup(ctx: Context) -> None:
        ctx.logger.info(f"Sending ChatMessage to {addr}: {text!r}")
        await ctx.send(addr, ChatMessage(
            timestamp=datetime.utcnow(),
            msg_id=uuid4(),
            content=[TextContent(type="text", text=text)],
        ))

    @sender.on_message(ChatMessage)
    async def _handle_reply(ctx: Context, sender_addr: str, msg: ChatMessage) -> None:
        reply_text = "".join(
            item.text for item in msg.content if isinstance(item, TextContent)
        )
        sender_storage["reply"] = reply_text
        ctx.logger.info(f"Reply received from {sender_addr}")
        print("\n" + "=" * 72)
        print("Hospital Agent reply (ASI:One stand-in):")
        print("=" * 72)
        print(reply_text)
        print("=" * 72 + "\n")

    @sender.on_message(ChatAcknowledgement)
    async def _handle_ack(ctx: Context, sender_addr: str, msg: ChatAcknowledgement) -> None:
        sender_storage["got_ack"] = True
        ctx.logger.info(f"Acknowledgement received from {sender_addr}")

    sender.run()


def run_donor_onboarding_demo(text: str | None = None) -> None:
    """Run the Donor Personal Agent onboarding demo in direct mode."""
    db = get_database()
    print(f"\n{SEPARATOR}")
    print("LifeLink — Donor Personal Agent Onboarding Demo (Direct Mode)")
    print(SEPARATOR)
    print(f"Backend: {db.backend}")

    db.reset()
    print("[seed] Cleared existing data")

    repos = build_repositories(db)
    dataset = seed_dataset(repos)
    print(f"[seed] {len(dataset.centers)} centers, {len(dataset.donors)} existing donors, "
          f"{len(dataset.inventory)} inventory records\n")

    # Build the Donor Personal Agent with origin coordinates (NYC as example)
    donor_agent = DonorOnboardingAgent(repos, origin_coords=(40.7128, -74.0060))

    # Build the request
    if text:
        donation_text = text
    else:
        donation_text = "I want to donate blood, I'm O+, last donated 2024-01-10, weekday mornings"

    print(f"{SEPARATOR}")
    print("Donor Onboarding Flow")
    print(SEPARATOR)
    print(f"Input: {donation_text}\n")

    # Run the onboarding flow
    reply = donor_agent.handle_chat_text(donation_text, DEMO_NOW, session_id="demo-session")

    print("Donor Agent Response:")
    print("=" * 72)
    print(reply)
    print("=" * 72 + "\n")

    # Show results
    donors = repos.donors.list()
    print(f"Total donors after onboarding: {len(donors)}")

    if len(donors) > len(dataset.donors):
        new_donor = donors[-1]
        print("New donor registered:")
        print(f"  ID: {new_donor.id}")
        print(f"  Blood type: {new_donor.blood_type.value}")
        print(f"  Last donation: {new_donor.last_donation}")
        print(f"  Available: {new_donor.available}")


def main() -> None:
    load_env()  # pick up real credentials from .env at runtime (Stripe, Agentverse, etc.)
    parser = argparse.ArgumentParser(
        description="Run the LifeLink Normal SLA multi-agent demo"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--direct", action="store_true", default=True,
                      help="Run in direct mode (default, no uAgents required)")
    mode.add_argument("--uagents", action="store_true",
                      help="Create uAgents (requires uagents installed)")

    parser.add_argument("--text", default=None,
                        help="Free-text blood request (default: structured B+ 5u 72h)")
    parser.add_argument(
        "--donate",
        default=None,
        help="Run donor onboarding demo with free-text (default: O+, 2024-01-10, weekday)"
    )
    parser.add_argument("--no-reset", action="store_true",
                        help="Do not clear existing data before seeding")

    # Agent start commands.
    parser.add_argument("--start-hospital", metavar="HOSPITAL_ID", nargs="?", const="hosp-1",
                        help="Start a Hospital uAgent (default: hosp-1, or specify hospital_id)")
    parser.add_argument("--start-orchestrator", action="store_true",
                        help="Start the Orchestrator uAgent")
    parser.add_argument("--start-discovery", action="store_true",
                        help="Start the Discovery uAgent")
    parser.add_argument("--start-payment", action="store_true",
                        help="Start the Payment uAgent")
    parser.add_argument("--start-custody", action="store_true",
                        help="Start the Custody uAgent")
    parser.add_argument("--start-center", metavar="CENTER_ID",
                        help="Start a Center uAgent by center_id")
    parser.add_argument("--start-donor", metavar="DONOR_ID",
                        help="Start a Donor uAgent by donor_id")
    parser.add_argument("--start-donor-personal", action="store_true",
                        help="Start the Donor Personal Agent for self-service onboarding")
    parser.add_argument("--start-all", action="store_true",
                        help="Start all 13 wired uAgents in one process via a Bureau")
    parser.add_argument("--chat", metavar="TEXT",
                        help="Run the ASI:One chat front door in-process with a live "
                             "payment gateway (prints Authorize/Capture handoff logs)")
    parser.add_argument("--send-chat", metavar="TEXT",
                        help="Send a ChatMessage over uAgents to a running Hospital "
                             "Agent (ASI:One network stand-in; requires --start-hospital)")
    parser.add_argument("--hospital-id", default=None,
                        help="Hospital ID for --send-chat or --chat (default: hosp-1)")
    parser.add_argument("--hospital-address", default=None,
                        help="Hospital Agent address for --send-chat (overrides --hospital-id)")
    parser.add_argument("--list-agents", action="store_true",
                        help="List all agent configurations + Agentverse mailbox status")

    args = parser.parse_args()

    if args.list_agents:
        list_agents()
        return

    if args.donate is not None:
        run_donor_onboarding_demo(args.donate)
        return

    if args.start_all:
        start_all_agents()
        return

    if args.chat is not None:
        run_direct_chat(args.chat, hospital_id=args.hospital_id)
        return

    if args.send_chat is not None:
        send_chat_message(
            args.send_chat,
            hospital_address=args.hospital_address,
            hospital_id=args.hospital_id,
        )
        return

    if args.start_hospital:
        start_single_agent("hospital", hospital_id=args.start_hospital)
        return
    if args.start_orchestrator:
        start_single_agent("orchestrator")
        return
    if args.start_discovery:
        start_single_agent("discovery")
        return
    if args.start_payment:
        start_single_agent("payment")
        return
    if args.start_custody:
        start_single_agent("custody")
        return
    if args.start_center:
        start_single_agent("center", center_id=args.start_center)
        return
    if args.start_donor:
        start_single_agent("donor", donor_id=args.start_donor)
        return
    if args.start_donor_personal:
        start_single_agent("donor-personal")
        return

    if args.uagents:
        print("uAgents mode: starting all agents...")
        print("Use --start-all to run all agents in a Bureau, or")
        print("use --start-* flags to start individual agents in separate terminals.")
        list_agents()
        return

    # Default: direct mode.
    run_direct_demo(text=args.text, no_reset=args.no_reset)


if __name__ == "__main__":
    main()
