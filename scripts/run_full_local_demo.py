"""Full local end-to-end demo (Plan A): one Bureau, no Agentverse, no clicks.

Runs the entire networked chat flow in a single process and drives it to
completion automatically:

    initiator (auto-confirms) -> hospital -> discovery -> hospital (Stripe gate)
      -> order placed -> center -> Slack agent + Calendar agent (donor outreach)
                                -> donor (replenishment reply)

To make it complete unattended this runner:

* forces the **dry-run payment path** (unsets ``STRIPE_SECRET_KEY``) so the
  hospital places the order without a hosted-checkout click;
* wires the standalone **Slack** and **Calendar** side agents into the SAME
  Bureau (stable seeds, no ports) and points the center at their addresses via
  ``LIFELINK_ADDR_SLACK_AGENT`` / ``LIFELINK_ADDR_CALENDAR_AGENT``;
* uses an **auto-confirming initiator** that replies "yes" to the confirm
  prompt (the only human turn the real ASI:One demo needs).

The LLM-written clinician messages (and the side agents' agentic copy) still use
ASI:One when ``ASI1_API_KEY`` is set. Decisions (discovery ranking, center
replenishment, donor accept) remain deterministic by design.

Run::

    python scripts/run_full_local_demo.py
    python scripts/run_full_local_demo.py --text "We need 4 units of A- within 72 hours."

This actually fires real Slack/Calendar side effects when those agents are
configured, so it doubles as a live integration check. Ctrl+C to stop.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lifelink.runtime import load_env  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

DEFAULT_REQUEST = "We need 8 units of A- within 72 hours."


def _build_auto_initiator(request_text: str, hospital_id: str = "hosp-1"):
    """ASI:One human stand-in that auto-confirms the order once."""
    from uagents import Agent, Context, Protocol
    from uagents_core.contrib.protocols.chat import (
        ChatAcknowledgement,
        ChatMessage,
        chat_protocol_spec,
    )

    from agents.chat_a2a import decode_chat, encode_chat
    from agents.config import agent_seed, hospital_address

    agent = Agent(name="lifelink-initiator", seed=agent_seed("initiator"))
    proto = Protocol(spec=chat_protocol_spec, name="lifelink-initiator-chat")
    # Per-process guard so we confirm exactly once. (NOT ctx.storage, which
    # persists across runs for this seed-derived agent and would skip the
    # confirm on a second run.)
    state = {"confirmed": False}

    @agent.on_event("startup")
    async def _kickoff(ctx: Context) -> None:
        ctx.logger.info(f"[initiator] -> hospital: {request_text!r}")
        await ctx.send(hospital_address(hospital_id), encode_chat(request_text))

    @proto.on_message(ChatMessage)
    async def _on_reply(ctx: Context, sender: str, msg: ChatMessage) -> None:
        await ctx.send(
            sender,
            ChatAcknowledgement(timestamp=datetime.utcnow(), acknowledged_msg_id=msg.msg_id),
        )
        text, _ = decode_chat(msg)
        ctx.logger.info(f"[initiator] <- hospital:\n{text}\n")
        low = text.lower()
        # Confirm exactly once, when the hospital asks us to pay/confirm or cancel.
        if not state["confirmed"] and ("cancel" in low and ("pay" in low or "confirm" in low)):
            state["confirmed"] = True
            ctx.logger.info("[initiator] -> hospital: 'yes' (confirming the order)")
            await ctx.send(sender, encode_chat("yes"))

    @proto.on_message(ChatAcknowledgement)
    async def _on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement) -> None:
        pass

    agent.include(proto)
    return agent


def main() -> int:
    parser = argparse.ArgumentParser(description="Full local end-to-end LifeLink demo.")
    parser.add_argument("--text", default=DEFAULT_REQUEST, help="Opening clinician request.")
    args = parser.parse_args()

    # 1) Load real credentials (ASI:One, Slack, Google), THEN force the dry-run
    #    payment path so the order places without a Stripe-checkout click.
    load_env()
    os.environ["STRIPE_SECRET_KEY"] = ""

    # 2) Seed the engineered scenario (8u A- <72h; center-1 is the rational pick).
    from agents.shared import get_shared_db_and_repos
    from lifelink.fixtures.demo_data import seed_agentic_demo

    db, repos = get_shared_db_and_repos()
    seed_agentic_demo(db, repos)

    # 3) Build the Bureau: ALL networked agents (now including the Slack + Calendar
    #    side agents, which are first-class seed-derived members) + an
    #    auto-confirming initiator. The Center resolves the side agents by their
    #    seed-derived addresses, so no env wiring is needed.
    #    The Bureau binds its OWN ASGI port only for external inbound traffic; all
    #    member agents route in-process by address, so this port just needs to be
    #    free (default 8000 is often taken by a running hospital agent).
    from uagents import Bureau

    from agents.config import calendar_agent_address, slack_agent_address
    from agents.networked_agents import build_all_networked_agents

    bureau_port = int(os.environ.get("LIFELINK_DEMO_BUREAU_PORT", "8137"))

    print("=" * 70)
    print("LifeLink full local end-to-end demo (dry-run payment, side agents wired)")
    print(f"  Slack agent    : {slack_agent_address()}")
    print(f"  Calendar agent : {calendar_agent_address()}")
    print(f"  Bureau port    : {bureau_port}")
    print(f"  Request        : {args.text}")
    print("=" * 70)

    bureau = Bureau(
        port=bureau_port, endpoint=f"http://127.0.0.1:{bureau_port}/submit"
    )
    for agent in build_all_networked_agents(repos, local=True):
        bureau.add(agent)
    bureau.add(_build_auto_initiator(args.text))
    bureau.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
